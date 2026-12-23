"""Experimental, opt-in crop recognizer for tableocr.extract(recognize=...).

Requires a local, native Transformers Florence-2 checkpoint (safetensors),
its processor files, and PyTorch. No Hugging Face model ID or custom code.
"""
import math
from pathlib import Path
import time

import tableocr


_TASK = '<OCR_WITH_REGION>'
MODEL_NAME = 'Florence-2-base'
MODEL_REVISION = '00921df66db728a9ceb750f5eca43e5c203a2051'
MODEL_URL = f'https://huggingface.co/florence-community/{MODEL_NAME}/resolve/{MODEL_REVISION}'
MODEL_FILES = {
    'added_tokens.json': '1d75deda84dfa81fb6c09301f3fed00f9695059568bbb1403a6bf299cd84fc37',
    'config.json': '2a4dfe9885d183da121f239ada734bd700ee6908b650a7a25ab32eb104fe1d7a',
    'generation_config.json': '0251459c49cc358ac033b5d4b8569e61ac22bde5d76be404b97a44cfb33fb12e',
    'merges.txt': '1ce1664773c50f3e0cc8842619a93edc4624525b728b188a9e0be33b7726adc5',
    'model.safetensors': '62f3e696da74f8869a68ddb529a9b3e14eb25b21c592cb3dea6179bf944df6a0',
    'preprocessor_config.json': '1396ec5a0a7adfe1c04fb777b09e8ba753be6dbb5868212ab3c3ef39d91fe031',
    'processor_config.json': 'cd0e3bf41a39b1276503fbd273bc03b9afc70d7a15ea681a92a1b4b77f858ee6',
    'special_tokens_map.json': '72ff172dc769bc1551b1b4211628ce3271643bc60379e4da45d85a9be9332c39',
    'tokenizer.json': '3ad7001f773409abe6bba33eac92662611a73d72f459bda2f00d2a221dd31ce4',
    'tokenizer_config.json': 'cb5f80bd9afa767bb1bb798ee5f0a79eae45239b8e72506166b4218175a16723',
    'vocab.json': 'ed19656ea1707df69134c4af35c8ceda2cc9860bf2c3495026153a133670ab5e',
}


def managed_model_dir():
    from runtime_bootstrap import venv_directory
    return venv_directory().parent / 'models' / MODEL_NAME / MODEL_REVISION


def install_model(log):
    """Download only pinned data files; publish the folder after verification."""
    import hashlib
    import shutil
    from tempfile import TemporaryDirectory
    from urllib.request import urlopen

    target = managed_model_dir()
    if target.exists():
        if all((target / name).is_file() for name in MODEL_FILES):
            log(f'Model files already installed: {target}')
            return target
        raise RuntimeError(f'Model folder is incomplete. Move it aside and retry: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    model_limit = 550 * 1024 ** 2
    if shutil.disk_usage(target.parent).free < model_limit:
        raise RuntimeError(f'Free at least 550 MiB at {target.parent} before downloading the model.')
    with TemporaryDirectory(dir=target.parent, prefix='.download-') as scratch:
        stage = Path(scratch) / 'model'
        stage.mkdir()
        for name, expected in MODEL_FILES.items():
            log(f'Downloading Florence-2: {name}')
            digest = hashlib.sha256()
            size = 0
            limit = model_limit if name.endswith('.safetensors') else 10 * 1024 ** 2
            deadline = time.monotonic() + 900
            with urlopen(f'{MODEL_URL}/{name}', timeout=60) as response, (stage / name).open('wb') as output:
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit or time.monotonic() >= deadline:
                        raise RuntimeError(f'Download limit exceeded for {name}.')
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != expected:
                raise RuntimeError(f'Checksum mismatch for {name}; model was not installed.')
        stage.rename(target)
    log(f'Florence-2 model installed: {target}')
    return target


def is_model_dir(path):
    """A folder that looks like a native local checkpoint (nothing is loaded)."""
    if not path:
        return False
    folder = Path(path).expanduser()
    return (folder.is_dir() and (folder / 'config.json').is_file()
            and any(folder.glob('*.safetensors')))


def runtime_available():
    """PyTorch and Transformers are importable, checked without importing them."""
    import importlib.util
    try:
        return all(importlib.util.find_spec(name) for name in ('torch', 'transformers'))
    except (ImportError, ValueError):
        return False


def resolve_model_dir(configured=''):
    """Prefer a valid manual override; otherwise discover an installed model."""
    if is_model_dir(configured):
        return str(Path(configured).expanduser().resolve())
    return discover_model_dir()


def discover_model_dir():
    """A checkpoint shipped beside the app or in the developer workspace."""
    from appinfo import bundle_root
    root = bundle_root()
    managed = managed_model_dir()
    if all((managed / name).is_file() for name in MODEL_FILES):
        return str(managed.resolve())
    for folder in (root / 'models' / MODEL_NAME, root.parent / '.models' / MODEL_NAME):
        if is_model_dir(folder):
            return str(folder.resolve())
    return None


def _words(regions, size):
    """Keep each backed region intact: Florence does not provide word splits."""
    width, height = size
    words = []
    for text, quad in zip(regions['labels'], regions['quad_boxes'], strict=True):
        if not isinstance(text, str) or not text.strip():
            continue
        if not isinstance(quad, (tuple, list)) or len(quad) != 8 or not all(
                isinstance(v, (int, float)) and math.isfinite(v) for v in quad):
            continue
        xs, ys = quad[::2], quad[1::2]
        left, top = max(0, min(xs)), max(0, min(ys))
        right, bottom = min(width, max(xs)), min(height, max(ys))
        if left < right and top < bottom:
            # The processor supplies no calibrated OCR confidence. Zero means
            # unverified on tableocr's numeric scale, not a probability.
            words.append({'text': text.strip(), 'bbox': [left, top, right, bottom],
                          'confidence': 0.0})
    return words


class FlorenceRecognizer:
    """Load once on first text request. Orientation remains Tesseract's job."""

    def __init__(self, model_dir):
        self.model_dir = Path(model_dir).expanduser().resolve()
        self._backend = None

    def _load(self):
        if not self.model_dir.is_dir():
            raise ValueError(f'Expected a local Florence-2 model directory: {self.model_dir}')
        try:
            import torch
            from transformers import Florence2ForConditionalGeneration, Florence2Processor
        except ImportError as error:
            raise RuntimeError('Florence OCR requires PyTorch and Transformers with native '
                               'Florence-2 support') from error
        local = dict(local_files_only=True, trust_remote_code=False)
        processor = Florence2Processor.from_pretrained(self.model_dir, **local)
        model = Florence2ForConditionalGeneration.from_pretrained(
            self.model_dir, dtype=torch.float32, use_safetensors=True, **local).eval()
        return torch, processor, model

    def __call__(self, image, budget, psm=6, osd=False):
        if osd:
            return tableocr.tesseract(image, budget, psm=psm, osd=True)
        budget.call()
        if self._backend is None:
            self._backend = self._load()
        torch, processor, model = self._backend
        budget.check()
        inputs = processor(text=_TASK, images=image.convert('RGB'), return_tensors='pt')
        deadline = time.monotonic() + budget.options.call_timeout

        def check_budget(input_ids, scores, **kwargs):
            budget.check()
            if time.monotonic() >= deadline:
                raise RuntimeError('Florence OCR region timeout exceeded')
            return False

        # oneDNN can fail to create Florence's vision conv2d primitive even in float32.
        with torch.inference_mode(), torch.backends.mkldnn.flags(enabled=False):
            # The checkpoint defaults to 3-beam search, which roughly triples
            # CPU time per region; greedy decoding reads the same text here.
            ids = model.generate(**inputs, do_sample=False, num_beams=1, max_new_tokens=1024,
                                 stopping_criteria=[check_budget])
        check_budget(None, None)
        text, = processor.batch_decode(ids, skip_special_tokens=False)
        result = processor.post_process_generation(text=text, task=_TASK, image_size=image.size)
        return _words(result[_TASK], image.size)
