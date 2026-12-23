"""Check the in-app view of a frozen build: install kind, About, dependency scan.

Run inside the frozen app:
    SummitFormConverter[.exe] --summit-selftest
Prints a report and exits non-zero on failure.
"""
import sys


def run():
    import appinfo
    import dependency_manager as manager
    failures = []

    def check(name, ok, detail=''):
        print(('ok   ' if ok else 'FAIL ') + name + (f' ({detail})' if detail else ''), flush=True)
        if not ok:
            failures.append(name)

    check('install kind is frozen', appinfo.install_kind() == 'frozen', appinfo.install_kind())
    check('python not managed', not appinfo.manages_python())
    check('bundled icon present', (appinfo.bundle_root() / 'summit-form-converter.png').is_file())
    check('licence bundled', (appinfo.bundle_root() / 'LICENSE').is_file())
    scan = manager.scan()
    missing = {name: status for name, status in scan['system'].items()
               if status.lower().startswith('missing') and name != 'ocrmypdf'}
    check('bundled packages import', not missing, str(missing) if missing else f"{len(scan['system'])} checked")
    print(f'{len(failures)} failure(s)')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(run())
