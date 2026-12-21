"""Fork-only packaging regression tests."""
import importlib.util
import os
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location('package', os.path.join(ROOT, 'scripts', 'package.py'))
package = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(package)


def test_addon_accepts_nexus_inputstream_adaptive():
    root = ET.parse(os.path.join(package.ADDON_DIR, 'addon.xml')).getroot()
    requirement = root.find("./requires/import[@addon='inputstream.adaptive']")
    assert requirement is not None
    version = tuple(int(part) for part in requirement.attrib['version'].split('.'))
    assert (20, 3, 14) <= version < (21, 0, 0)  # 20.3.14 fixed headers on subtitle stream requests
