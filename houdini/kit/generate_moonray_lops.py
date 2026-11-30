# Copyright 2026 theo-s | Gramoria
# SPDX-License-Identifier: Apache-2.0
"""Generate the MoonRay Solaris nodes (LOP HDAs): Render Settings, Light Filter, Mesh Light and
Geometry Settings.

Each node is a subnet around a Python Script LOP calling moonraylops.<function>(node, stage); the
logic lives in python/moonraylops.py, so it can change without regenerating the nodes. Parameters
for MoonRay attributes (light filter classes, MeshLight, geometry overrides, scene variables) are
built from MoonRay's class descriptions, like the shader nodes (generate_moonray_kit.py): each one
carries tags naming the attribute it sets.

Run with hython, with python/ on the Python path:
    hython generate_moonray_lops.py --classes moonray_classes.json --out otls/moonray_lops.hda
"""

import argparse
import json
import os
import sys

import hou

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generate_moonray_kit import nice_label, parm_name  # noqa: E402

AUTHOR_CODE = """import moonraylops
moonraylops.{function}(hou.pwd().parent(), hou.pwd().editableStage())
"""
SKIPPED_TYPES = ("Mat4d", "Mat4f")
SCALAR_TYPES = ("Bool", "Int", "Long", "Float", "Double", "String", "Rgb", "Vec2f", "Vec3f")
GEOMETRY_CLASSES = ("RdlMeshGeometry", "RdlCurveGeometry", "RdlPointGeometry")
# geometry attributes Hydra derives from the USD itself: overriding them would contradict the prim
GEOMETRY_FROM_USD = ("is_subd", "orientation", "subd_boundary", "subd_fvar_linear", "subd_scheme",
                     "curve_type")
# scene variables not offered: the Standard tab or hdMoonray set them (camera, layer, resolution;
# motion blur and its steps come from the delegate setting and the camera shutter - hdMoonray
# ignores them as scene variables), object references hdMoonray cannot set from a render setting
# (dicing camera, EXR header metadata, primary AOV), and internal fallbacks (fatal_*)
SCENE_VARIABLES_SKIPPED = ("camera", "layer", "image_width", "image_height", "motion_steps",
                           "enable_motion_blur", "fatal_bool", "fatal_int")
# hdMoonray's own render settings (RenderSettings.cc descriptors), authored as moonray:<name>
DELEGATE_SETTINGS = (
    # name, label, type, default, help
    ("executionMode", "Execution Mode", "String", "auto",
     "Auto renders vectorized, or scalar when the scene uses a feature vector mode lacks. XPU traces rays "
     "on the NVIDIA GPU (OptiX) and shades vectorized on the CPU; it falls back to vectorized when the GPU "
     "cannot be used or the scene has round curves or more than 2 motion samples."),
    ("enableMotionBlur", "Enable Motion Blur", "Bool", True, "Motion blur from the camera shutter and geometry velocities."),
    ("doubleSided", "Double Sided", "Bool", True,
     "All geometry double-sided; single-sided per prim with primvars:moonray:side_type = 1."),
    ("forcePolygon", "Force Polygon", "Bool", False, "Render subdivision surfaces as their polygon cage."),
    ("maxMeshResolution", "Maximum Mesh Resolution", "Float", 0.0,
     "Upper limit of mesh_resolution on every mesh (0: no limit)."),
    ("info", "Show Info Messages", "Bool", False, "MoonRay info messages, including the render summary."),
    ("debug", "Show Debug Messages", "Bool", False, "MoonRay and hdMoonray debug messages (many)."),
)
DELEGATE_MENUS = {
    "executionMode": (("auto", "Auto"), ("vectorized", "Vectorized"), ("scalar", "Scalar"), ("xpu", "XPU (GPU)")),
}
# MeshLight attributes the node shows as standard UsdLux light inputs, or handles itself
MESHLIGHT_HANDLED = ("geometry", "node_xform", "light_filters", "map_shader", "parts", "intensity",
                     "exposure", "color", "normalized", "label")


def _float(value, default=0.0):
    try:
        return float(str(value).rstrip("fF"))
    except (TypeError, ValueError):
        return default


def attributeParm(prefix, attr_name, attr, group=None):
    """A Houdini parm template for one rdl2 attribute (None when it is not editable here)."""
    t = attr["attrType"]
    meta = attr.get("metadata") or {}
    name = "%s_%s" % (prefix, attr_name) if prefix else attr_name
    label = nice_label(attr_name, meta.get("label"), group)
    default = attr.get("default")
    tags = {"moonray::attribute": attr_name, "moonray::type": t}
    if t == "Bool":
        parm = hou.ToggleParmTemplate(name, label, default_value=bool(default))
    elif t in ("Int", "Long") and attr.get("enum"):
        items = sorted(attr["enum"].items(), key=lambda kv: kv[1])
        tags["moonray::enum"] = ",".join(str(v) for _, v in items)
        values = [v for _, v in items]
        parm = hou.MenuParmTemplate(name, label, [str(v) for v in values], [k for k, _ in items],
                                    default_value=values.index(default) if default in values else 0)
    elif t in ("Int", "Long"):
        parm = hou.IntParmTemplate(name, label, 1, default_value=(int(default or 0),))
    elif t in ("Float", "Double"):
        parm = hou.FloatParmTemplate(name, label, 1, default_value=(_float(default),),
                                     min=_float(meta.get("min"), 0.0), max=_float(meta.get("max"), 10.0),
                                     min_is_strict=False, max_is_strict=False)
    elif t == "Rgb":
        parm = hou.FloatParmTemplate(name, label, 3, default_value=tuple(default or (0, 0, 0)),
                                     look=hou.parmLook.ColorSquare, naming_scheme=hou.parmNamingScheme.RGBA)
    elif t in ("Vec2f", "Vec3f"):
        size = int(t[3])
        parm = hou.FloatParmTemplate(name, label, size, default_value=tuple(default or [0] * size))
    elif t == "String":
        if attr.get("filename"):
            tags["moonray::file"] = "1"
            parm = hou.StringParmTemplate(name, label, 1, default_value=(default or "",),
                                          string_type=hou.stringParmType.FileReference)
        else:
            parm = hou.StringParmTemplate(name, label, 1, default_value=(default or "",))
    else:
        return None
    if meta.get("comment"):
        parm.setHelp(" ".join(meta["comment"].split()))
    parm.setTags(tags)
    return parm


def _primParm(name, label, default="", many=False, help_text=""):
    parm = hou.StringParmTemplate(name, label, 1, default_value=(default,))
    parm.setTags({"sidefx::usdpathtype": "primlist" if many else "prim"})
    if help_text:
        parm.setHelp(help_text)
    return parm


def _transformFolder():
    folder = hou.FolderParmTemplate("transform", "Transform", folder_type=hou.folderType.Collapsible)
    folder.addParmTemplate(hou.FloatParmTemplate("t", "Translate", 3))
    folder.addParmTemplate(hou.FloatParmTemplate("r", "Rotate", 3))
    folder.addParmTemplate(hou.FloatParmTemplate("s", "Scale", 3, default_value=(1, 1, 1)))
    return folder


def lightFilterParms(classes):
    filters = sorted(n for n, c in classes.items() if c.get("type") == "LightFilter")
    group = hou.ParmTemplateGroup()
    group.append(_primParm("primpath", "Primitive Path", "/lights/$OS"))
    group.append(hou.MenuParmTemplate("filterclass", "Filter", filters, filters,
                                      default_value=filters.index("BarnDoorLightFilter")))
    group.append(_primParm("lights", "Lights", many=True,
                           help_text="Lights this filter is added to (their light:filters)."))
    group.append(_transformFolder())
    for cls in filters:
        folder = hou.FolderParmTemplate(cls, cls, folder_type=hou.folderType.Simple)
        folder.setConditional(hou.parmCondType.HideWhen, "{ filterclass != %s }" % cls)
        attrs = classes[cls].get("attributes") or {}
        for attr_name in sorted(attrs, key=lambda n: attrs[n].get("order", 0)):
            attr = attrs[attr_name]
            if attr_name == "projector":
                folder.addParmTemplate(_primParm("%s_projector" % cls, "Projector Camera"))
            elif attr_name == "light_filters":
                folder.addParmTemplate(_primParm("%s_light_filters" % cls, "Light Filters", many=True))
            elif attr_name in ("node_xform", "texture_map") or attr["attrType"] in SKIPPED_TYPES:
                continue
            else:
                parm = attributeParm(cls, attr_name, attr)
                if parm:
                    folder.addParmTemplate(parm)
        group.append(folder)
    return group


def meshLightParms(classes):
    group = hou.ParmTemplateGroup()
    group.append(_primParm("primpath", "Primitive Path", "/lights/$OS"))
    group.append(_primParm("geometry", "Geometry", help_text=(
        "The mesh whose surface emits. MoonRay emits from its own copy of it and cannot also render "
        "the mesh, so this node hides it; set Visible In Camera below to see the emitting surface.")))
    group.append(hou.FloatParmTemplate("intensity", "Intensity", 1, default_value=(1,)))
    group.append(hou.FloatParmTemplate("exposure", "Exposure", 1, default_value=(0,), min=-10, max=10))
    group.append(hou.FloatParmTemplate("color", "Color", 3, default_value=(1, 1, 1),
                                       look=hou.parmLook.ColorSquare, naming_scheme=hou.parmNamingScheme.RGBA))
    group.append(hou.ToggleParmTemplate("normalize", "Normalize Power", default_value=True))
    folder = hou.FolderParmTemplate("moonray", "MoonRay", folder_type=hou.folderType.Collapsible)
    attrs = classes["MeshLight"]["attributes"]
    for attr_name in sorted(attrs, key=lambda n: attrs[n].get("order", 0)):
        if attr_name in MESHLIGHT_HANDLED or attrs[attr_name]["attrType"] in SKIPPED_TYPES:
            continue
        parm = attributeParm("MeshLight", attr_name, attrs[attr_name])
        if parm:
            folder.addParmTemplate(parm)
    group.append(folder)
    return group


def _scalarAttributes(info):
    attrs = info.get("attributes") or {}
    return {n: a for n, a in attrs.items() if a["attrType"] in SCALAR_TYPES}


def geometrySettingsParms(classes):
    """Every scalar attribute of MoonRay's geometry classes that a primvar may override: those all
    geometry shares, then the mesh-only and curve/point-only ones."""
    per_class = {c: _scalarAttributes(classes[c]) for c in GEOMETRY_CLASSES}
    mesh = per_class["RdlMeshGeometry"]
    common = [n for n in mesh if all(n in per_class[c] for c in GEOMETRY_CLASSES)]
    sections = (
        ("Common", "RdlMeshGeometry", common),
        ("Meshes", "RdlMeshGeometry", [n for n in mesh if n not in common]),
        ("Curves and Points", "RdlCurveGeometry",
         [n for n in per_class["RdlCurveGeometry"] if n not in common]),
    )
    group = hou.ParmTemplateGroup()
    group.append(_primParm("primpattern", "Primitives", "%type:Mesh", many=True,
                           help_text="Geometry the overrides apply to."))
    for label, cls, names in sections:
        attrs = per_class[cls]
        folder = hou.FolderParmTemplate(parm_name(label.lower()), label, folder_type=hou.folderType.Collapsible)
        for attr_name in sorted(names, key=lambda n: attrs[n].get("order", 0)):
            if attr_name in GEOMETRY_FROM_USD:
                continue
            parm = attributeParm(None, attr_name, attrs[attr_name])
            if parm is None:
                continue
            toggle = hou.ToggleParmTemplate("set_" + attr_name, "", default_value=False)
            toggle.setJoinWithNext(True)
            toggle.hideLabel(True)
            parm.setConditional(hou.parmCondType.DisableWhen, "{ set_%s == 0 }" % attr_name)
            folder.addParmTemplate(toggle)
            folder.addParmTemplate(parm)
        group.append(folder)
    return group


def sceneVariableTabs(classes):
    """The MoonRay tab: every scene variable, in MoonRay's own groups (the tabs Houdini's Render
    Settings LOP shows for MoonRay), as sv_<variable> parameters."""
    info = classes["SceneVariables"]
    attrs = _scalarAttributes(info)
    grouping = info.get("grouping") or {}
    groups = grouping.get("groups") or {}
    order = list(grouping.get("order") or groups)
    grouped = {a for members in groups.values() for a in members}
    sections = [(g, groups[g]) for g in order if g in groups]
    sections.append(("Other", [n for n in attrs if n not in grouped]))
    all_attrs = info.get("attributes") or {}
    moonray = hou.FolderParmTemplate("moonray_tab", "MoonRay", folder_type=hou.folderType.Tabs)
    for label, members in sections:
        # own prefix: a group can share its name with a variable ("Frame" / frame)
        tab = hou.FolderParmTemplate(parm_name("svtab_" + label.lower()), label, folder_type=hou.folderType.Tabs)
        for name in sorted((m for m in members if m in all_attrs and m not in SCENE_VARIABLES_SKIPPED),
                           key=lambda n: all_attrs[n].get("order", 0)):
            for parm in sceneVariableParms(name, all_attrs[name], label):
                tab.addParmTemplate(parm)
        if tab.parmTemplates():
            moonray.addParmTemplate(tab)
    return moonray


def sceneVariableParms(name, attr, group):
    """Parameters for one scene variable: one parm, or a "set" toggle + value for the vectors
    whose default is an "unset" sentinel (windows, debug pixel); a text field for name lists."""
    t = attr["attrType"]
    if t == "IntVector":
        size = len(attr.get("default") or []) or 4
        parm = hou.IntParmTemplate("sv_" + name, nice_label(name, (attr.get("metadata") or {}).get("label"), group), size)
        parm.setTags({"moonray::attribute": name, "moonray::type": t})
        parm.setConditional(hou.parmCondType.DisableWhen, "{ set_sv_%s == 0 }" % name)
        toggle = hou.ToggleParmTemplate("set_sv_" + name, "", default_value=False)
        toggle.setJoinWithNext(True)
        toggle.hideLabel(True)
        return [toggle, parm]
    if t == "StringVector":
        parm = hou.StringParmTemplate("sv_" + name, nice_label(name, (attr.get("metadata") or {}).get("label"), group), 1)
        parm.setTags({"moonray::attribute": name, "moonray::type": t})
        parm.setHelp("Space-separated list.")
        return [parm]
    parm = attributeParm("sv", name, attr, group)
    return [parm] if parm else []


def delegateSettingsFolder():
    folder = hou.FolderParmTemplate("delegate", "MoonRay Delegate", folder_type=hou.folderType.Collapsible)
    for name, label, t, default, help_text in DELEGATE_SETTINGS:
        if t == "Bool":
            parm = hou.ToggleParmTemplate("dg_" + name, label, default_value=default)
        elif t == "String":
            items = DELEGATE_MENUS[name]
            parm = hou.StringParmTemplate("dg_" + name, label, 1, default_value=(default,),
                                          menu_items=[i[0] for i in items], menu_labels=[i[1] for i in items])
        else:
            parm = hou.FloatParmTemplate("dg_" + name, label, 1, default_value=(default,), min=0, max=1024)
        parm.setHelp(help_text)
        parm.setTags({"moonray::attribute": name, "moonray::type": t})
        folder.addParmTemplate(parm)
    return folder


def renderSettingsParms(classes):
    group = hou.ParmTemplateGroup()
    standard = hou.FolderParmTemplate("standard_tab", "Standard", folder_type=hou.folderType.Tabs)
    standard.addParmTemplate(_primParm("settingspath", "Render Settings Path", "/Render/rendersettings"))
    standard.addParmTemplate(_primParm("camera", "Camera", "/cameras/camera1"))
    standard.addParmTemplate(hou.IntParmTemplate("resolution", "Resolution", 2, default_value=(1920, 1080)))
    standard.addParmTemplate(hou.StringParmTemplate("picture", "Output Picture", 1,
                                                    default_value=("$HIP/render/$HIPNAME.$OS.$F4.exr",),
                                                    string_type=hou.stringParmType.FileReference))
    aovs = hou.FolderParmTemplate("aovs", "AOVs", folder_type=hou.folderType.Collapsible)
    for parm, label in (("aov_diffuse", "Diffuse"), ("aov_specular", "Specular"), ("aov_mirror", "Mirror"),
                        ("aov_transmission", "Transmission"), ("aov_emission", "Emission"),
                        ("aov_albedo", "Albedo"), ("aov_normal", "Normal (N)"), ("aov_depth", "Depth")):
        aovs.addParmTemplate(hou.ToggleParmTemplate(parm, label, default_value=False))
    custom = hou.FolderParmTemplate("custom_aovs", "Light Path Expressions", folder_type=hou.folderType.MultiparmBlock)
    custom.addParmTemplate(hou.StringParmTemplate("aov_name#", "Name", 1))
    custom.addParmTemplate(hou.StringParmTemplate("aov_lpe#", "LPE", 1))
    aovs.addParmTemplate(custom)
    standard.addParmTemplate(aovs)
    standard.addParmTemplate(delegateSettingsFolder())
    group.append(standard)
    group.append(sceneVariableTabs(classes))
    return group


NODES = (
    # type name, label, icon, moonraylops function, parm builder
    ("moonray::rendersettings::1.0", "MoonRay Render Settings", "LOP_rendersettings", "renderSettings",
     renderSettingsParms),
    ("moonray::lightfilter::1.0", "MoonRay Light Filter", "LOP_lightfilter", "lightFilter", lightFilterParms),
    ("moonray::meshlight::1.0", "MoonRay Mesh Light", "LOP_light", "meshLight", meshLightParms),
    ("moonray::geometrysettings::1.0", "MoonRay Geometry Settings", "LOP_editproperties", "geometrySettings",
     geometrySettingsParms),
)
TOOLS_SHELF = """<?xml version="1.0" encoding="UTF-8"?>
<shelfDocument>
  <tool name="$HDA_DEFAULT_TOOL" label="$HDA_LABEL" icon="$HDA_ICON">
    <toolMenuContext name="viewer">
      <contextNetType>LOP</contextNetType>
    </toolMenuContext>
    <toolMenuContext name="network">
      <contextOpType>$HDA_TABLE_AND_NAME</contextOpType>
    </toolMenuContext>
    <toolSubmenu>MoonRay</toolSubmenu>
    <script scriptType="python"><![CDATA[import loptoolutils

loptoolutils.genericTool(kwargs, '$HDA_NAME')]]></script>
    <keywordList>
      <keyword>MoonRay</keyword>
    </keywordList>
  </tool>
</shelfDocument>
"""


def build(classes, out_path):
    """Write one HDA library holding the MoonRay LOP nodes."""
    if os.path.exists(out_path):
        os.remove(out_path)
    stage = hou.node("/stage")
    for type_name, label, icon, function, parms in NODES:
        subnet = stage.createNode("subnet", type_name.split("::")[1])
        output = next(c for c in subnet.children() if c.type().name() == "output")
        script = subnet.createNode("pythonscript", "author")
        script.setInput(0, subnet.indirectInputs()[0])
        script.parm("python").set(AUTHOR_CODE.format(function=function))
        output.setInput(0, script)
        node = subnet.createDigitalAsset(name=type_name, hda_file_name=out_path, description=label,
                                         min_num_inputs=1, max_num_inputs=1)
        definition = node.type().definition()
        definition.setParmTemplateGroup(parms(classes))
        definition.setIcon(icon)
        definition.addSection("Tools.shelf", TOOLS_SHELF)
        node.destroy()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--classes", required=True, help="rdl2_json_exporter output (.json)")
    parser.add_argument("--out", required=True, help="HDA library to write")
    args = parser.parse_args(argv)
    with open(args.classes) as handle:
        classes = json.load(handle)["scene_classes"]
    build(classes, args.out)
    sys.stdout.write("%d MoonRay LOP nodes written to %s\n" % (len(NODES), args.out))


if __name__ == "__main__":
    main()
