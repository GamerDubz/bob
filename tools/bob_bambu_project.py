"""Replace placeholder meshes in a local two-slot Bambu Studio project."""

import argparse
import io
import json
from pathlib import Path
import re
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZipInfo

CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PROD = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"
BAMBU = "http://schemas.bambulab.com/package/2021"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
MODEL = "3D/3dmodel.model"
OBJECT = "3D/Objects/object_1.model"
PROJECT = "Metadata/project_settings.config"
CONFIG = "Metadata/model_settings.config"
LIMIT = 64 * 1024 * 1024

ET.register_namespace("", CORE[1:-1])
ET.register_namespace("p", PROD[1:-1])


def require(condition, error):
    if not condition:
        raise ValueError(error)


def read(archive, path):
    matches = [entry for entry in archive.infolist() if entry.filename == path]
    require(len(matches) == 1 and matches[0].file_size <= LIMIT,
            f"expected one {path} entry up to 64 MiB")
    return archive.read(matches[0])


def xml(archive, path):
    data = read(archive, path).decode("utf-8")
    require("<!DOCTYPE" not in data.upper(), "DTD is not supported")
    return ET.fromstring(data)


def mm_model(archive, path):
    model = xml(archive, path)
    require(model.tag == CORE + "model" and model.get("unit") == "millimeter",
            f"{path} must explicitly use millimetres")
    return model


def bambu_model(version):
    model = ET.Element(CORE + "model", unit="millimeter", requiredextensions="p",
                       attrib={"xmlns:BambuStudio": BAMBU})
    ET.SubElement(model, CORE + "metadata", name="BambuStudio:3mfVersion").text = version
    return model


def component_node(parent, name, **attrs):
    return ET.SubElement(parent, CORE + name, attrib={PROD + "UUID": str(uuid4()), **attrs})


def index(elements, key, label):
    result = {e.get(key): e for e in elements}
    require(bool(result) and None not in result and "" not in result
            and len(result) == len(elements), f"expected unique {label}")
    return result


def one(node, path):
    matches = node.findall(path)
    require(len(matches) == 1, f"expected one {path.rsplit('/', 1)[-1].split('}')[-1]} entry")
    return matches[0]


def colour(value):
    require(isinstance(value, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", value),
            "expected a six-digit display colour")
    return value.upper()


def flat_meshes(archive):
    model = mm_model(archive, MODEL)
    resources = one(model, CORE + "resources")
    palette = one(resources, CORE + "basematerials")
    objects = index(resources.findall(CORE + "object"), "id", "Bob mesh IDs")
    require(len(resources) == 1 + len(objects), "expected flat Bob core meshes")
    builds = model.findall(CORE + "build/" + CORE + "item")
    require(all("transform" not in e.attrib for e in builds), "Bob build transforms are not supported")
    require(set(index(builds, "objectid", "Bob build items")) == set(objects),
            "expected one build item per Bob mesh")
    named = {}
    for name, obj in index(list(objects.values()), "name", "Bob mesh names").items():
        mesh = one(obj, CORE + "mesh")
        require(mesh.tag == CORE + "mesh" and obj.get("pid") == palette.get("id"),
                f"{name!r} is not a flat mesh with a base colour")
        slot = int(obj.get("pindex", "-1"))
        require(0 <= slot < len(palette), f"invalid base colour in {name!r}")
        verts, tris = list(mesh)
        require(verts.tag == CORE + "vertices" and tris.tag == CORE + "triangles"
                and len(verts) and len(tris), f"{name!r} needs vertices and triangles")
        for v in verts:
            require(v.tag == CORE + "vertex" and set(v.attrib) == set("xyz") and not len(v)
                    and all(abs(float(v.get(k))) <= 1_000_000 for k in "xyz"),
                    f"invalid coordinates in {name!r}")
        for t in tris:
            require(t.tag == CORE + "triangle" and set(t.attrib) == {"v1", "v2", "v3"} and not len(t),
                    f"only unpainted Bob mesh triangles are supported in {name!r}")
            ids = {int(t.get(k)) for k in ("v1", "v2", "v3")}
            require(len(ids) == 3 and min(ids) >= 0 and max(ids) < len(verts),
                    f"invalid triangle in {name!r}")
        named[name] = mesh, colour(palette[slot].get("displaycolor"))
    return named


def filament_colours(data):
    settings = json.loads(data.decode("utf-8"))
    require(isinstance(settings, dict), "invalid Bambu project settings")
    nozzle = settings.get("nozzle_diameter")
    require(isinstance(nozzle, list) and len(nozzle) == 1 and 0 < float(nozzle[0]) <= 10,
            "expected a single-nozzle Bambu template")
    require(all(isinstance(settings.get(k), str) and settings[k].strip()
                for k in ("printer_model", "printer_settings_id", "print_settings_id")),
            "expected real machine and process presets in the Bambu template")
    for key in ("filament_settings_id", "filament_type", "filament_extruder_variant",
                "filament_self_index", "filament_colour"):
        values = settings.get(key)
        require(isinstance(values, list) and len(values) == 2
                and all(isinstance(v, str) and v.strip() for v in values),
                f"expected two filament slots with {key} in the Bambu template")
    require(not any(settings.get(k) for k in ("print_host", "printhost_apikey", "printhost_password",
                                               "physical_printer_settings_id", "access_code")),
            "use a template without a physical printer or stored print-host credentials")
    colors = list(map(colour, settings["filament_colour"]))
    require(colors[0] != colors[1], "use two distinct template filament colours")
    return colors


def metadata(el):
    return {m.get("key"): m.get("value") for m in el.findall("metadata") if "key" in m.attrib}


def note(el, **values):
    for k, v in values.items():
        ET.SubElement(el, "metadata", key=k, value=str(v))


def replace(native, template, mapping):
    meshes = flat_meshes(native)
    root = mm_model(template, MODEL)
    producer = root.find(CORE + 'metadata[@name="Application"]')
    version = root.find(CORE + 'metadata[@name="BambuStudio:3mfVersion"]')
    require(producer is not None and re.fullmatch(r"BambuStudio-[0-9.]+", producer.text or "")
            and version is not None and version.text == "1", "use a Bambu Studio-saved project template")
    settings = read(template, PROJECT)
    colors = filament_colours(settings)
    assembly = one(one(root, CORE + "resources"), CORE + "object")
    item = one(one(root, CORE + "build"), CORE + "item")
    model_settings = xml(template, CONFIG)
    group = one(model_settings, "object")
    instance = one(one(model_settings, "plate"), "model_instance")
    assembly_id = assembly.get("id", "")
    require(re.fullmatch(r"[1-9][0-9]{0,8}", assembly_id)
            and item.get("objectid") == assembly_id == group.get("id")
            and metadata(instance).get("object_id") == assembly_id,
            "expected one matching Bambu assembly, build item and plate instance")
    components = index(assembly.findall(CORE + "components/" + CORE + "component"),
                       "objectid", "Bambu components")
    paths = {c.get(PROD + "path") for c in components.values()}
    require(len(paths) == 1 and None not in paths, "expected one shared Bambu component model")
    body_path, = paths
    require(re.fullmatch(r"/3D/Objects/object_[1-9][0-9]*\.model", body_path),
            "unsupported Bambu component path")
    child = mm_model(template, body_path[1:])
    objects = index(child.findall(CORE + "resources/" + CORE + "object"), "id", "Bambu meshes")
    parts = index(group.findall("part"), "id", "Bambu volume settings")
    require(set(components) == set(objects) == set(parts)
            and all(re.fullmatch(r"[1-9][0-9]{0,8}", ident) for ident in objects)
            and all(len(o) == 1 and o[0].tag == CORE + "mesh" for o in objects.values()),
            "expected one self-contained Bambu component model")
    names = {metadata(part).get("name"): ident for ident, part in parts.items()}
    require(len(names) == len(parts) and all(names), "give template volumes unique names")
    require(isinstance(mapping, dict) and all(isinstance(v, str) for v in mapping.values())
            and set(mapping) == set(meshes) and set(mapping.values()) == set(names)
            and len(mapping) == len(names), "map Bob and template part names one-to-one")

    config = ET.Element("config")
    config_obj = ET.SubElement(config, "object", id=assembly_id)
    note(config_obj, name="Bob assembly", extruder=1)
    root = bambu_model(version.text)
    ET.SubElement(root, CORE + "metadata", name="Application").text = producer.text
    ET.SubElement(root, CORE + "metadata", name="Description").text = "Bob meshes in a Bambu Studio template"
    resources = ET.SubElement(root, CORE + "resources")
    model = component_node(resources, "object", id=assembly_id, type="model")
    joined = ET.SubElement(model, CORE + "components")
    child = bambu_model(version.text)
    models = ET.SubElement(child, CORE + "resources")
    slots = set()
    for name, placeholder in mapping.items():
        ident = names[placeholder]
        mesh, rgb = meshes[name]
        component_node(models, "object", id=ident, type="model").append(mesh)
        component_node(joined, "component", objectid=ident, **{PROD + "path": "/" + OBJECT})
        fields = metadata(parts[ident])
        role = parts[ident].get("subtype")
        part = ET.SubElement(config_obj, "part", id=ident, subtype=role or "")
        if role == "normal_part":
            slot = fields.get("extruder")
            require(slot in ("1", "2") and rgb == colors[int(slot) - 1],
                    f"Bob display colour disagrees with template slot for {name!r}")
            note(part, name=name, extruder=slot)
            slots.add(slot)
        elif role == "modifier_part":
            fill = fields.get("sparse_infill_density", "")
            require(fill.endswith("%") and 0 <= float(fill[:-1]) <= 100,
                    f"use an infill-modifier template volume for {name!r}")
            note(part, name=name, sparse_infill_density=fill)
        else:
            raise ValueError(f"unsupported Bambu volume role for {name!r}")
    require(slots == {"1", "2"}, "both template slots must have printable parts")

    build = component_node(root, "build")
    component_node(build, "item", objectid=assembly_id, printable="1")
    plate = ET.SubElement(config, "plate")
    note(plate, plater_id=1, plater_name="Bob assembly", locked="false")
    note(ET.SubElement(plate, "model_instance"), object_id=assembly_id, instance_id=0, identify_id=1)
    ET.SubElement(config, "assemble")

    def rel(path):
        return (f'<Relationships xmlns="{REL}"><Relationship Target="/{path}" Id="rel-1" '
                'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    types = (f'<Types xmlns="{TYPES}"><Default Extension="rels" '
             'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
             '<Default Extension="config" ContentType="application/octet-stream"/></Types>')
    entries = {MODEL: root, OBJECT: child, CONFIG: config}
    result = io.BytesIO()
    with ZipFile(result, "w", ZIP_DEFLATED) as archive:
        for name, node in entries.items():
            archive.writestr(ZipInfo(name), ET.tostring(node, encoding="utf-8", xml_declaration=True), ZIP_DEFLATED)
        for name, data in (("[Content_Types].xml", types), ("_rels/.rels", rel(MODEL)),
                           ("3D/_rels/3dmodel.model.rels", rel(OBJECT)), (PROJECT, settings)):
            archive.writestr(ZipInfo(name), data, ZIP_DEFLATED)
    return result.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path, help="Bob core 3MF produced with eval --scene")
    parser.add_argument("template", type=Path, help="local Bambu Studio project with placeholder volumes")
    parser.add_argument("output", type=Path, help="new unsliced Bambu Studio project")
    parser.add_argument("--map", required=True, help="JSON object mapping Bob names to template volume names")
    args = parser.parse_args()
    try:
        require(all(p.stat().st_size <= LIMIT for p in (args.native, args.template)),
                "input archives must be at most 64 MiB each")
        with ZipFile(args.native) as native, ZipFile(args.template) as template:
            data = replace(native, template, json.loads(args.map))
        with args.output.open("xb") as file:
            file.write(data)
    except (OSError, BadZipFile, ET.ParseError, KeyError, TypeError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()
