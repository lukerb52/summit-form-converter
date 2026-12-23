"""Offline contract tests; no Florence checkpoint, torch or OCR binary needed."""
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import florenceocr
from tableocr import Budget, Options


class FlorenceTests(unittest.TestCase):
    def test_lazy_native_loader_and_crop_contract(self):
        task = '<OCR_WITH_REGION>'
        torch, transformers = Mock(), Mock()
        torch.inference_mode.side_effect = nullcontext
        torch.backends.mkldnn.flags.side_effect = lambda *, enabled: nullcontext()
        load_processor = transformers.Florence2Processor.from_pretrained
        load_model = transformers.Florence2ForConditionalGeneration.from_pretrained
        processor = load_processor.return_value
        processor.return_value = {'input_ids': object()}
        processor.batch_decode.return_value = ['generated text with location tokens']
        processor.post_process_generation.return_value = {task: {
            'labels': [' item 01 ', '003'],
            'quad_boxes': [[3, 6, 18, 4, 20, 10, 1, 12], [-1, 14, 6, 14, 6, 22, -1, 22]]}}
        image = Mock(size=(50, 20))
        budget = Budget(Options(max_calls=2))
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                sys.modules, torch=torch, transformers=transformers):
            recognize = florenceocr.FlorenceRecognizer(directory)
            load_model.assert_not_called()
            load_processor.assert_not_called()
            for psm in (6, 7):
                self.assertEqual(recognize(image, budget, psm=psm), [
                    {'text': 'item 01', 'confidence': 0.0, 'bbox': [1, 4, 20, 12]},
                    {'text': '003', 'confidence': 0.0, 'bbox': [0, 14, 6, 20]}])
            local = dict(local_files_only=True, trust_remote_code=False)
            path = Path(directory).resolve()
            load_model.assert_called_once_with(path, dtype=torch.float32, use_safetensors=True, **local)
            load_processor.assert_called_once_with(path, **local)
            processor.assert_called_with(text=task, images=image.convert.return_value, return_tensors='pt')
            model = load_model.return_value.eval.return_value
            processor.batch_decode.assert_called_with(model.generate.return_value, skip_special_tokens=False)
            processor.post_process_generation.assert_called_with(
                text=processor.batch_decode.return_value[0], task=task, image_size=(50, 20))
            with self.assertRaisesRegex(RuntimeError, 'call limit'):
                recognize(image, budget)
            self.assertEqual(model.generate.call_count, 2)
            torch.backends.mkldnn.flags.assert_called_with(enabled=False)

    def test_no_boxes_invented_for_invalid_regions(self):
        bad = [[3, 3] * 4, [float('nan'), 0] * 4, [], [30, 10, 40, 10, 40, 15, 30, 15]]
        regions = {'labels': ['x'] * len(bad), 'quad_boxes': bad}
        self.assertEqual(florenceocr._words(regions, (20, 20)), [])

    def test_osd_delegates_even_without_model_directory(self):
        recognize = florenceocr.FlorenceRecognizer('not-present/model')
        budget, image = Budget(Options()), object()
        with patch.object(florenceocr.tableocr, 'tesseract', return_value=90) as osd:
            self.assertEqual(recognize(image, budget, osd=True), 90)
            osd.assert_called_once_with(image, budget, psm=6, osd=True)
            self.assertEqual(budget.calls, 0)  # delegate owns this call
        with self.assertRaisesRegex(ValueError, 'local Florence-2 model directory'):
            recognize(image, budget)

    def test_optional_dependencies_only_needed_for_text(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, torch=None):
            recognize = florenceocr.FlorenceRecognizer(directory)
            with self.assertRaisesRegex(RuntimeError, 'requires PyTorch'):
                recognize(object(), Budget(Options()))

    def test_model_install_publishes_only_verified_files(self):
        import hashlib
        import io
        files = {'config.json': b'{}', 'model.safetensors': b'weights'}
        digests = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}

        def response(url, timeout):
            return io.BytesIO(files[url.rsplit('/', 1)[-1]])

        with tempfile.TemporaryDirectory() as directory, \
                patch('shutil.disk_usage', return_value=Mock(free=1024 ** 3)):
            target = Path(directory) / 'model'
            with patch.object(florenceocr, 'MODEL_FILES', digests), \
                    patch.object(florenceocr, 'managed_model_dir', return_value=target), \
                    patch('urllib.request.urlopen', side_effect=response):
                self.assertEqual(florenceocr.install_model(lambda message: None), target)
            self.assertEqual((target / 'model.safetensors').read_bytes(), b'weights')

            bad = Path(directory) / 'bad'
            with patch.object(florenceocr, 'MODEL_FILES', {'config.json': '0' * 64}), \
                    patch.object(florenceocr, 'managed_model_dir', return_value=bad), \
                    patch('urllib.request.urlopen', side_effect=response), \
                    self.assertRaisesRegex(RuntimeError, 'Checksum mismatch'):
                florenceocr.install_model(lambda message: None)
            self.assertFalse(bad.exists())
