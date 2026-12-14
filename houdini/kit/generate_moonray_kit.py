# Copyright 2026 theo-s | Gramoria
# SPDX-License-Identifier: Apache-2.0
"""Generate the MoonRay shader nodes (VOP HDAs) for Houdini from MoonRay's own class descriptions.

Every shader class of the MoonRay install becomes one node, so the kit always matches the renderer
it ships with: new classes (LayerMap_v2, NoiseWorleyMap_v3...) appear, removed ones disappear,
parameters, defaults, menus, ranges, folders and help follow the shader declarations.

Input is the JSON written by rdl2_json_exporter. Node type names stay "Vop::DW_MOONRAY::<Class>::1",
the names of the original hand-made kit, so existing scenes keep working.

Run with hython:
    hython generate_moonray_kit.py --classes moonray_classes.json --template <a kit .hda> \
        --out otls/moonray_shaders.hda
--template is any node of the original kit, used as the container of each new node: its name,
type properties, parameters, inputs, outputs, help and tab menu are all rewritten.
"""

import argparse
import ast
import json
import os
import re
import sys

import hou

# rdl2 scene class type -> (tab submenu, icon, output type, output name)
SHADER_TYPES = {
    "Material": ("Materials", "VOP_raytrace", "surface", "surface"),
    "DwaBaseLayerable": ("Materials", "VOP_raytrace", "surface", "surface"),
    "DwaBaseHairLayerable": ("Hair", "VOP_pbrhair", "surface", "surface"),
    "Map": ("Maps", "VOP_texture", "vector", "map"),
    "NormalMap": ("Normal Maps", "SOP_normal", "vector4", "normalmap"),
    "Displacement": ("Displacement", "VOP_displace", "displacement", "displacement"),
    "Volume": ("Volumes", "VOP_texture3d", "volume", "volume"),
    "DisplayFilter": ("Display Filters", "VOP_shadinglayer", "struct_FuzzySet", "displayfilter"),
}
# classes that are not artist shaders: test shaders, and the USD preview shaders hdMoonray maps
# Houdini's own USD Preview nodes to
SKIP_PREFIXES = ("Test", "Usd", "ND_")

# object references an input connects, by the interface the attribute expects
CONNECTION_INPUT = {
    "Material": "surface", "DwaBase": "surface", "DwaBaseLayerable": "surface",
    "DwaBaseHairLayerable": "surface", "NormalMap": "vector4", "Displacement": "displacement",
    "Map": "vector", "Volume": "volume", "RenderOutput": "struct_FuzzySet",
}
# MoonRay ramp interpolation -> Houdini basis (MoonRay's exponential up/down have no equivalent)
RAMP_BASIS = {0: "constant", 1: "linear", 2: "linear", 3: "linear", 4: "hermite", 5: "catmull-rom",
              6: "monotonecubic"}
# Type properties of an externally defined shader: parameters come from the DialogScript, the (empty)
# contents stay locked. Written explicitly, so the kit does not depend on how the template was saved.
TYPE_PROPERTIES = """SaveSpareParms := 0;
CheckExternal := 1;
SaveIcon := 1;
GzipContents := 1;
ContentsCompressionType := 1;
UnlockOnCreate := 0;
SaveCachedCode := 0;
LockContents := 1;
MakeDefault := 1;
UseDSParms := 1;
ForbidOutsideParms := 1;
PrefixDroppedParmLabel := 0;
PrefixDroppedParmName := 0;
ParmsFromVfl := 0;
"""
DOCS = "https://docs.openmoonray.org/user-reference/scene-objects/"
DOC_SECTIONS = {
    "Map": "maps", "NormalMap": "normal-maps", "Displacement": "displacement",
    "DisplayFilter": "display-filters", "Volume": "volumes", "DwaBaseHairLayerable": "materials/hair",
    "DwaBaseLayerable": "materials/dwa",
}


def quote(text):
    """Double-quoted DialogScript string."""
    return '"%s"' % str(text).replace("\\", "\\\\").replace('"', '\\"')


def number(value):
    """Shortest text for a number taken from rdl2 metadata ("1.0f" -> 1)."""
    value = float(str(value).rstrip("fF"))
    return "%d" % value if value.is_integer() else repr(value)


def parm_name(text):
    """A valid Houdini parameter name ([A-Za-z_][A-Za-z0-9_]*) from a group or label."""
    name = re.sub(r"\W", "_", text)
    return name if not name[:1].isdigit() else "_" + name


def nice_label(name, label, group):
    """Parameter label: the declared label (else the name), minus a leading group name."""
    words = (label or name).replace("_", " ").split()
    if group and len(words) > 1 and " ".join(words).lower().startswith(group.lower() + " "):
        words = words[len(group.split()):]
    return " ".join(w if any(c.isupper() for c in w) else w.capitalize() for w in words)


class ShaderClass:
    """One rdl2 shader class and the Houdini node generated for it."""

    def __init__(self, name, info):
        self.name = name
        self.kind = info["type"]
        self.attrs = info.get("attributes") or {}
        grouping = info.get("grouping") or {}
        self.groups = grouping.get("groups") or {}
        self.group_order = grouping.get("order") or list(self.groups)
        self.group_of = {a: g for g, members in self.groups.items() for a in members}
        self.ramps = self._find_ramps()

    @property
    def type_name(self):
        return "Vop::DW_MOONRAY::%s::1" % self.name

    @property
    def label(self):
        return "MoonRay %s" % self.name

    def ordered(self, names):
        return sorted(names, key=lambda n: self.attrs[n].get("order", 0))

    def _find_ramps(self):
        """<prefix>positions + <prefix>colors|values + <prefix>interpolations -> one ramp parm."""
        ramps = {}
        for name, attr in self.attrs.items():
            if not name.endswith("positions") or attr["attrType"] != "FloatVector":
                continue
            prefix = name[:-len("positions")]
            for values, kind in (("colors", "ramp_rgb"), ("values", "ramp_flt")):
                if prefix + values in self.attrs and prefix + "interpolations" in self.attrs:
                    ramps[prefix] = (kind, prefix + values)
        return ramps

    def ramp_members(self):
        return {p + s for p, (_, v) in self.ramps.items() for s in ("positions", "interpolations")} | \
               {v for _, v in self.ramps.values()}

    # ---- inputs -------------------------------------------------------------------------------
    def input_type(self, attr):
        """VOP input type of an attribute, None when it cannot be connected."""
        t = attr["attrType"]
        if t == "SceneObject*":
            return CONNECTION_INPUT.get(attr.get("interface"), "string")
        if t.endswith("Vector"):
            return None
        if attr.get("interface") == "Map":
            return "vector"
        return {"Bool": "int", "Int": "int", "Long": "int", "Float": "float", "Double": "float",
                "String": "string", "Rgb": "vector", "Rgba": "vector4", "Vec2f": "vector",
                "Vec3f": "vector", "Vec3d": "vector", "Vec4f": "vector4", "Mat4d": "matrix",
                "Mat4f": "matrix"}.get(t)

    # ---- parameters ---------------------------------------------------------------------------
    def disable_when(self, name):
        """DialogScript disablewhen from the 'enable if' / 'disable when' metadata."""
        meta = self.attrs[name].get("metadata") or {}
        clauses = []
        if meta.get("disable when"):
            clauses.append(meta["disable when"].replace('"', "'"))
        enable_if = meta.get("enable if")
        if enable_if:
            match = re.search(r"\{.*\}", enable_if)
            conditions = ast.literal_eval(match.group(0)) if match else {}
            for other, value in conditions.items():
                target = self.attrs.get(other)
                if not target:
                    continue
                if target["attrType"] == "Bool":
                    value = "1" if str(value).lower() == "true" else "0"
                elif target.get("enum") or target["attrType"] == "String":
                    value = "'%s'" % value
                clauses.append("{ %s != %s }" % (other, value))
        return " ".join(clauses).replace("'", '\\"')

    def parm_block(self, name, indent):
        """DialogScript parm { } for one attribute (None when the attribute has no parameter)."""
        attr = self.attrs[name]
        meta = attr.get("metadata") or {}
        t = attr["attrType"]
        default = attr.get("default")
        lines = ["name    %s" % quote(name),
                 "label   %s" % quote(nice_label(name, meta.get("label"), self.group_of.get(name)))]
        if t == "SceneObject*" or t == "SceneObjectVector":
            lines += ["type    oppath", "invisible", 'default { "" }']
        elif attr.get("enum"):
            items = sorted(attr["enum"].items(), key=lambda kv: kv[1])
            names = dict((v, k) for k, v in items)
            lines += ["type    string", "default { %s }" % quote(names.get(default, items[0][0])),
                      "menu    {\n%s\n%s}" % ("\n".join("%s    %s %s" % (indent, quote(k), quote(k))
                                                         for k, _ in items), indent)]
        elif t == "Bool":
            lines += ["type    toggle", 'default { "%d" }' % (1 if default else 0)]
        elif t in ("Int", "Long"):
            lines += ["type    integer", 'default { "%d" }' % (default or 0)]
        elif t in ("Float", "Double"):
            lines += ["type    float", 'default { "%s" }' % number(default or 0)]
        elif t == "String":
            lines += ["type    %s" % ("file" if attr.get("filename") else "string"),
                      "default { %s }" % quote(default or "")]
        elif t in ("Rgb", "Rgba"):
            values = default or [0] * (3 if t == "Rgb" else 4)
            lines += ["type    color" if t == "Rgb" else "type    color4", "size    %d" % len(values),
                      "default { %s }" % " ".join(quote(number(v)) for v in values)]
        elif t in ("Vec2f", "Vec3f", "Vec3d", "Vec4f"):
            values = default or [0] * int(t[3])
            lines += ["type    %s" % {"2": "vector2", "3": "vector", "4": "vector4"}[t[3]],
                      "size    %d" % len(values),
                      "default { %s }" % " ".join(quote(number(v)) for v in values)]
        else:
            return None  # matrices, other arrays: connection only
        if meta.get("comment"):
            lines.append("help    %s" % quote(" ".join(meta["comment"].split())))
        when = self.disable_when(name)
        if when:
            lines.append('disablewhen "%s"' % when)
        if "min" in meta or "max" in meta:
            lines.append("range   { %s %s }" % (number(meta.get("min", 0)), number(meta.get("max", 1))))
        if t == "SceneObject*" or t == "SceneObjectVector":
            lines.append('parmtag { "oprelative" "." }')
        lines.append('parmtag { "moonray::is_parm" "1" }')
        inner = indent + "    "
        return "%sparm {\n%s\n%s}" % (indent, "\n".join(inner + l for l in lines), indent)

    def ramp_block(self, prefix, indent):
        """Houdini ramp parm for a positions/values/interpolations triplet."""
        kind, values_attr = self.ramps[prefix]
        positions = self.attrs[prefix + "positions"].get("default") or []
        values = self.attrs[values_attr].get("default") or []
        interps = self.attrs[prefix + "interpolations"].get("default") or []
        keys = []
        for i, pos in enumerate(positions):
            value = values[i] if i < len(values) else (0, 0, 0)
            basis = RAMP_BASIS.get(interps[i] if i < len(interps) else 1, "linear")
            if kind == "ramp_rgb":
                keys.append("%dpos ( %s ) %dc ( %s ) %dinterp ( %s )" % (
                    i + 1, number(pos), i + 1, " ".join(number(c) for c in value), i + 1, basis))
            else:
                keys.append("%dpos ( %s ) %dvalue ( %s ) %dinterp ( %s )" % (
                    i + 1, number(pos), i + 1, number(value), i + 1, basis))
        label = (prefix.rstrip("_").replace("_", " ") or "ramp").title()
        lines = ["name    %s" % quote(prefix + "ramp"), "label   %s" % quote(label),
                 "type    %s" % kind, 'default { "%d" }' % max(len(positions), 2)]
        when = self.disable_when(values_attr)
        if when:
            lines.append('disablewhen "%s"' % when)
        lines += ["range   { 1! 10 }", 'parmtag { "moonray::is_parm" "1" }',
                  'parmtag { "rampbasis_var" "%sinterpolations" }' % prefix,
                  'parmtag { "rampkeys_var" "%spositions" }' % prefix,
                  'parmtag { "rampvalues_var" "%s" }' % values_attr]
        if keys:
            lines.append('parmtag { "%s" %s }' % ("rampcolordefault" if kind == "ramp_rgb" else "rampfloatdefault",
                                                  quote(" ".join(keys))))
        inner = indent + "    "
        return "%sparm {\n%s\n%s}" % (indent, "\n".join(inner + l for l in lines), indent)

    def parms_for(self, names, indent):
        """Parm blocks for attributes in order; each ramp is emitted once, at its positions attr."""
        blocks = []
        for name in self.ordered(names):
            prefix = next((p for p in self.ramps if name == p + "positions"), None)
            if prefix is not None:
                blocks.append(self.ramp_block(prefix, indent))
            elif name not in self.ramp_members():
                block = self.parm_block(name, indent)
                if block:
                    blocks.append(block)
        return blocks

    def folders(self):
        """Top-level parms, then one collapsible folder per group (subgroups nested)."""
        loose = [n for n in self.attrs if n not in self.group_of]
        out = self.parms_for(loose, "    ")
        for group in self.group_order:
            members = [m for m in self.groups.get(group, []) if m in self.attrs]
            if not members:
                continue
            body = []
            plain = [m for m in members if not (self.attrs[m].get("metadata") or {}).get("subgroup")]
            body += self.parms_for(plain, "        ")
            subgroups = []
            for m in self.ordered(members):
                sub = (self.attrs[m].get("metadata") or {}).get("subgroup")
                if sub and sub not in subgroups:
                    subgroups.append(sub)
            for sub in subgroups:
                subs = [m for m in members if (self.attrs[m].get("metadata") or {}).get("subgroup") == sub]
                inner = self.parms_for(subs, "            ")
                body.append('        groupcollapsible {\n            name    %s\n            label   %s\n'
                            '            grouptag { "group_type" "collapsible" }\n\n%s\n        }'
                            % (quote(parm_name("_folder_%s_%s" % (group, sub))), quote(sub.title()),
                               "\n".join(inner)))
            out.append('    groupcollapsible {\n        name    %s\n        label   %s\n'
                       '        grouptag { "group_type" "collapsible" }\n\n%s\n    }'
                       % (quote(parm_name("_folder_%s" % group)), quote(group), "\n".join(body)))
        return out

    # ---- whole sections -----------------------------------------------------------------------
    def dialog_script(self):
        """The node's DialogScript: shader declaration, inputs, output, parameters."""
        _, _, out_type, out_name = SHADER_TYPES[self.kind]
        inputs = []
        for name in self.ordered(self.attrs):
            if name in self.ramp_members():
                continue
            attr = self.attrs[name]
            in_type = self.input_type(attr)
            if in_type:
                label = nice_label(name, (attr.get("metadata") or {}).get("label"), self.group_of.get(name))
                connect = attr.get("bindable") or attr["attrType"] == "SceneObject*"
                inputs.append((in_type, name, label, 0 if connect else 1))
        text = ["# Dialog script for %s generated by generate_moonray_kit.py" % self.type_name, "", "{",
                "    name\t%s" % self.type_name, "    script\t%s" % self.name,
                "    label\t%s" % quote(self.label), "", "    rendermask\tmoonray", "    externalshader 1",
                "    shadertype\tgeneric"]
        text += ["\tinput\t%s\t%s\t%s" % (t, n, quote(l)) for t, n, l, _ in inputs]
        text.append("    output\t%s\t%s\t%s" % (out_type, out_name, quote(out_name.title())))
        text += ["\tinputflags\t%s\t%d" % (n, f) for _, n, _, f in inputs]
        text.append('\tsignature\t"Default Inputs"\tdefault\t{ %s }'
                    % " ".join([t for t, _, _, _ in inputs] + [out_type]))
        text += ["", "    help {", '\t""', "    }", ""]
        text += self.folders()
        text.append("}")
        return "\n".join(text) + "\n"

    def tools_shelf(self):
        submenu = SHADER_TYPES[self.kind][0]
        return """<?xml version="1.0" encoding="UTF-8"?>
<shelfDocument>
  <tool name="$HDA_DEFAULT_TOOL" label="$HDA_LABEL" icon="$HDA_ICON">
    <toolMenuContext name="viewer">
      <contextNetType>VOP</contextNetType>
    </toolMenuContext>
    <toolMenuContext name="network">
      <contextOpType>$HDA_TABLE_AND_NAME</contextOpType>
    </toolMenuContext>
    <toolSubmenu>MoonRay/%s</toolSubmenu>
    <script scriptType="python"><![CDATA[import voptoolutils

voptoolutils.genericTool(kwargs, '$HDA_NAME')]]></script>
    <keywordList>
      <keyword>MoonRay</keyword>
    </keywordList>
  </tool>
</shelfDocument>
""" % submenu

    def help_url(self):
        section = DOC_SECTIONS.get(self.kind, "materials")
        if self.kind == "Material" and self.name.startswith("Dwa"):
            section = "materials/dwa"
        return "%s%s/%s/" % (DOCS, section, self.name)


def load_classes(path):
    with open(path) as handle:
        classes = json.load(handle)["scene_classes"]
    return [ShaderClass(name, info) for name, info in sorted(classes.items())
            if info.get("type") in SHADER_TYPES and not name.startswith(SKIP_PREFIXES)]


def build(classes, template, out_path):
    """Write one HDA library holding a node per class."""
    hou.hda.installFile(template)
    source = hou.hda.definitionsInFile(template)[0]
    if os.path.exists(out_path):
        os.remove(out_path)
    for cls in classes:
        source.copyToHDAFile(out_path, new_name=cls.type_name, new_menu_name=cls.label)
    hou.hda.installFile(out_path)
    definitions = {d.nodeTypeName(): d for d in hou.hda.definitionsInFile(out_path)}
    for cls in classes:
        d = definitions[cls.type_name]
        # template sections that do not describe this node (newer kits also save a subnet: Contents)
        for stale in ("dw_otl_data", "Comment", "CreateScript", "Version", "Contents.gz", "InternalFileOptions"):
            if stale in d.sections():
                d.removeSection(stale)
        d.addSection("TypePropertiesOptions", TYPE_PROPERTIES)
        d.addSection("DialogScript", cls.dialog_script())
        d.addSection("Tools.shelf", cls.tools_shelf())
        d.addSection("HelpUrl", cls.help_url())
        d.setIcon(SHADER_TYPES[cls.kind][1])
        d.setDescription(cls.label)
    hou.hda.uninstallFile(template)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--classes", required=True, help="rdl2_json_exporter output (.json)")
    parser.add_argument("--template", required=True, help="any node .hda of the original MoonRay kit")
    parser.add_argument("--out", required=True, help="HDA library to write")
    args = parser.parse_args(argv)
    classes = load_classes(args.classes)
    build(classes, args.template, args.out)
    sys.stdout.write("%d MoonRay shader nodes written to %s\n" % (len(classes), args.out))


if __name__ == "__main__":
    main()
