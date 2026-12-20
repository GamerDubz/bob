"""Native Bob → Bambu template companion → real Bambu Studio. See docs/BAMBU_PROJECT.md."""
from collections import Counter
from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/bob_bambu_project.py"
CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PATH = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"
MODEL = "3D/3dmodel.model"
SETTINGS = "Metadata/project_settings.config"
CONFIG = "Metadata/model_settings.config"
MAPPING = {"body": "body_1", "trim": "trim_1", "dense": "dense_1"}
SCRIPT = """units("mm")
body=box(18,14,6,at=(31,28,3))|color(1,0,0)
trim=box(6,14,6,at=(43.5,28,3))|color(0,0,1)
dense=box(4,4,3,at=(31,28,2.5))
"""
IDENTITY = (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)


def world(p, matrix):
    return tuple(sum(p[i] * matrix[i * 3 + j] for i in range(3)) + matrix[j + 9]
                 for j in range(3))


def transform(el):
    return tuple(map(float, el.get("transform").split())) if el.get("transform") else IDENTITY


def oriented(mesh, *matrices):
    vertices = [tuple(float(v.get(a)) for a in "xyz")
                for v in mesh.findall(CORE + "vertices/" + CORE + "vertex")]
    for matrix in matrices:
        vertices = [world(v, matrix) for v in vertices]
    out = Counter()
    for f in mesh.findall(CORE + "triangles/" + CORE + "triangle"):
        a, b, c = (vertices[int(f.get(k))] for k in ("v1", "v2", "v3"))
        out[min((a,b,c), (b,c,a), (c,a,b))] += 1
    return out


def metadata(el):
    return {x.get("key"): x.get("value") for x in el.findall("metadata") if "key" in x.attrib}


def model_project(path):
    with ZipFile(path) as z:
        root = ET.fromstring(z.read(MODEL))
        cfg = ET.fromstring(z.read(CONFIG))
        assembly, = root.findall(CORE + "resources/" + CORE + "object")
        item, = root.findall(CORE + "build/" + CORE + "item")
        assert root.get("unit") == "millimeter" and assembly.get("id") == item.get("objectid")
        parts = {p.get("id"): p for p in cfg.findall("object/part")}
        result = {}
        for component in assembly.findall(CORE + "components/" + CORE + "component"):
            obj_id = component.get("objectid")
            packed = ET.fromstring(z.read(component.get(PATH).lstrip("/")))
            obj, = [o for o in packed.findall(CORE + "resources/" + CORE + "object") if o.get("id") == obj_id]
            part = parts[obj_id]
            m = metadata(part)
            result[m["name"]] = (oriented(obj.find(CORE + "mesh"), transform(component), transform(item)),
                                 part.get("subtype"), m)
        return result


@unittest.skipUnless(all(k in os.environ for k in ("BOB", "BAMBU_TEMPLATE", "BAMBU_STUDIO")),
                     "requires native Bob, real Bambu Studio, and the template described in docs/BAMBU_PROJECT.md")
class BambuProject(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.bob = Path(os.environ["BOB"]).resolve()
        self.template = Path(os.environ["BAMBU_TEMPLATE"]).resolve()
        self.bambu = Path(os.environ["BAMBU_STUDIO"]).resolve()
        self.src = self.work / "native.3mf"
        self.out = self.work / "project.3mf"
        subprocess.run([str(self.bob), "eval", "--scene", "--out", str(self.src), "-"],
                       input=SCRIPT, text=True, capture_output=True, check=True, timeout=20)

    def convert(self, mapping=MAPPING, template=None, source=None):
        return subprocess.run([sys.executable, str(TOOL), str(source or self.src),
                               str(template or self.template), str(self.out),
                               "--map", json.dumps(mapping)], text=True,
                              capture_output=True, cwd=self.work, timeout=20)

    def check_geometry(self, path):
        source = {}
        with ZipFile(self.src) as z:
            root = ET.fromstring(z.read(MODEL))
            self.assertEqual(root.get("unit"), "millimeter")
            for obj in root.findall(CORE + "resources/" + CORE + "object"):
                source[obj.get("name")] = oriented(obj.find(CORE + "mesh"))
        result = model_project(path)
        self.assertEqual(set(result), set(source))
        self.assertEqual(sum(sum(t.values()) for t in source.values()), 36)
        for name in source:
            self.assertEqual(result[name][0], source[name])
        for name, slot in (("body", "1"), ("trim", "2")):
            self.assertEqual(result[name][1], "normal_part")
            self.assertEqual(result[name][2]["extruder"], slot)
        self.assertEqual(result["dense"][1], "modifier_part")
        self.assertEqual(result["dense"][2]["sparse_infill_density"], "85%")

    def test_real_native_project_slices_and_reopens(self):
        convert = self.convert()
        self.assertEqual(convert.returncode, 0, convert.stderr)
        self.check_geometry(self.out)
        before = model_project(self.template)
        after = model_project(self.out)
        for name, placeholder in MAPPING.items():
            self.assertNotEqual(before[placeholder][0], after[name][0])
        sliced = self.work / "sliced.3mf"
        cmd = [str(self.bambu), "--arrange", "0", "--orient", "0", "--slice", "0",
               "--debug", "2", "--export-3mf", str(sliced), str(self.out)]
        run = subprocess.run(cmd, capture_output=True, text=True, cwd=self.work, timeout=40)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.check_geometry(sliced)
        with ZipFile(sliced) as z:
            info = ET.fromstring(z.read("Metadata/slice_info.config"))
            slots = {f.get("id"): f for f in info.findall(".//filament")}
            for slot, color in (("1", "#FF0000"), ("2", "#0000FF")):
                self.assertEqual(slots[slot].get("color"), color)
                self.assertEqual(slots[slot].get("directly_used"), "true")
                self.assertEqual(slots[slot].get("used_for_object"), "true")
                self.assertGreater(float(slots[slot].get("used_m")), 0)
            self.assertIn("Metadata/plate_1.gcode", z.namelist())

    def rewrite(self, path, name, update, extras=()):
        target = self.work / ("changed-" + str(len(list(self.work.iterdir()))) + "-" + path.name)
        with ZipFile(path) as z, ZipFile(target, "w", ZIP_DEFLATED) as out:
            for entry in z.namelist():
                old = z.read(entry)
                out.writestr(entry, update(old) if entry == name else old)
            for key, content in extras:
                out.writestr(key, content)
        return target

    def test_keeps_only_settings_and_needed_project_entries(self):
        def add_marker(data):
            root = ET.fromstring(data)
            ET.SubElement(root, CORE + "metadata", name="DesignerUserId").text = "authorship-marker-fixture"
            return ET.tostring(root)
        decorated = self.rewrite(self.template, MODEL, add_marker,
                                 [("Metadata/old_fake_toolpath.gcode", b"stale data fixture")])
        run = self.convert(template=decorated)
        self.assertEqual(run.returncode, 0, run.stderr)
        with ZipFile(decorated) as template, ZipFile(self.out) as output:
            self.assertEqual(output.read(SETTINGS), template.read(SETTINGS))
            self.assertFalse(any(n.endswith(".gcode") or n.endswith(".png") for n in output.namelist()))
            self.assertNotIn(b"authorship-marker-fixture", output.read(MODEL))
        denied = self.convert(template=decorated)
        self.assertNotEqual(denied.returncode, 0)
        self.check_geometry(self.out)

    def test_rejects_wrong_color_missing_volume_units_and_transforms(self):
        swapped = {**MAPPING, "body":"trim_1", "trim":"body_1"}
        for mapping, template, source, error in (
                (swapped, None, None, "colour"),
                ({"body": "body_1"}, None, None, "one-to-one"),
                (MAPPING, self.src, None, "Bambu"),
                (MAPPING, None, self.rewrite(self.src, MODEL,
                    lambda data: data.replace(b'millimeter', b'inch')), "millimetres"),
                (MAPPING, None, self.rewrite(self.src, MODEL, lambda data:
                    data.replace(b'<item ', b'<item transform="1 0 0 0 1 0 0 0 1 1 0 0" ')),
                 "transforms")):
            with self.subTest(error=error):
                run = self.convert(mapping, template, source)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(error.lower(), run.stderr.lower())
                self.assertFalse(self.out.exists())

    def test_rejects_template_credentials_and_invalid_source_mesh(self):
        stale = self.rewrite(self.template, SETTINGS, lambda data:
                             json.dumps({**json.loads(data), "printhost_apikey":"test-marker"}))
        with_stale = self.convert(template=stale)
        self.assertNotEqual(with_stale.returncode, 0)
        self.assertIn("credentials", with_stale.stderr)
        self.assertNotIn("test-marker", with_stale.stderr)
        mesh = self.rewrite(self.src, MODEL, lambda data: data.replace(b'v1="0"', b'v1="99999"', 1))
        damaged = self.convert(source=mesh)
        self.assertNotEqual(damaged.returncode, 0)
        self.assertIn("invalid triangle", damaged.stderr)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
