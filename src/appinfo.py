"""How Summit was installed, so features that manage Python fit the distribution.

- ``frozen``:  PyInstaller bundle (Windows installer). Python packages are inside
  the bundle; there is no interpreter to switch or pip-install into.
- ``system-package``: installed by a distro package manager (AUR/pacman, deb...).
  Python dependencies come from the package manager; a private venv would mix
  Qt builds. Users update through their package manager.
- ``source``: a checkout or pip/pipx install; the managed venv workflow applies.
"""
import os
import sys
from pathlib import Path

__version__ = '1.0.0'
APP_ID = 'summit-form-converter'


def install_kind():
    override = os.environ.get('SUMMIT_INSTALL_KIND')
    if override in ('frozen', 'system-package', 'source'):
        return override
    if getattr(sys, 'frozen', False):
        return 'frozen'
    here = Path(__file__).resolve()
    if os.name != 'nt' and (here.is_relative_to('/usr/lib') or here.is_relative_to('/usr/share')):
        return 'system-package'
    return 'source'


def manages_python():
    """True when Summit may create/switch a managed venv and pip-install into it."""
    return install_kind() == 'source'


def bundle_root():
    """Directory containing bundled data: the PyInstaller bundle, the source
    checkout (or source ZIP) whose src/ folder holds the modules, or the
    installed modules."""
    if hasattr(sys, '_MEIPASS'):
        return Path(sys._MEIPASS)
    here = Path(__file__).resolve().parent
    if here.name == 'src' and (here.parent / 'pyproject.toml').is_file():
        return here.parent
    return here


def external_environment(env=None):
    """Do not make system tools load PyInstaller's bundled Linux libraries."""
    result = dict(os.environ if env is None else env)
    if getattr(sys, 'frozen', False):
        for key in ('LD_LIBRARY_PATH', 'LIBPATH'):
            original = result.get(key + '_ORIG')
            if original:
                result[key] = original
            else:
                result.pop(key, None)
    return result


def update_hint():
    kind = install_kind()
    if kind == 'frozen':
        return 'Python libraries are bundled with this installer. Reinstall or update Summit to change them.'
    if kind == 'system-package':
        return ('Python libraries are provided by your package manager. Update with your AUR helper '
                '(for example "yay -Syu"), not from inside Summit.')
    return ''
