import importlib.util
import os
import xml.etree.ElementTree as ET
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location('package', os.path.join(ROOT, 'scripts', 'package.py'))
package = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(package)


def _reuse_line(zip_path):
    with zipfile.ZipFile(zip_path) as archive:
        xml = archive.read('plugin.video.youtube/addon.xml').decode('utf-8')
    return next(line.strip() for line in xml.splitlines() if 'reuselanguageinvoker' in line)


def test_release_zip_reuses_the_language_invoker(tmp_path):
    target, _ = package.package(package.ADDON_DIR, str(tmp_path))
    assert not target.endswith('-debug.zip')
    assert _reuse_line(target) == package.REUSE_ON


def test_debug_zip_turns_reuse_off(tmp_path):
    target, _ = package.package(package.ADDON_DIR, str(tmp_path), debug=True)
    assert target.endswith('-debug.zip')
    assert _reuse_line(target) == package.REUSE_OFF


def test_addon_accepts_nexus_inputstream_adaptive():
    root = ET.parse(os.path.join(package.ADDON_DIR, 'addon.xml')).getroot()
    requirement = root.find("./requires/import[@addon='inputstream.adaptive']")
    assert requirement is not None
    version = tuple(int(part) for part in requirement.attrib['version'].split('.'))
    assert (20, 3, 14) <= version < (21, 0, 0)  # 20.3.14 fixed headers on subtitle stream requests
