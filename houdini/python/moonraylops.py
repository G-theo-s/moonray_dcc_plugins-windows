# Copyright 2026 theo-s | Gramoria
# SPDX-License-Identifier: Apache-2.0
"""What the MoonRay LOP nodes author on the USD stage.

Each MoonRay LOP is a small HDA around a Python Script LOP that calls one of the functions below
with the HDA node and the editable stage (see kit/generate_moonray_lops.py, which also builds the
nodes' parameters from MoonRay's class descriptions). Parameter naming:
    <class>_<attribute>     a MoonRay attribute of the selected class (light filters, mesh light)
    set_<attribute> / <attribute>   a geometry override and its "set" toggle
Only parameters changed from their default are authored, so MoonRay's own defaults apply.
"""

import hou
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender

# ------------------------------------------------------------------------------------------------
# helpers


def _authorValue(prim, name, value, value_type):
    attr = prim.CreateAttribute(name, value_type, custom=False)
    attr.Set(value)
    return attr


def _sdfType(attr_type, is_file):
    """USD value type of an rdl2 attribute type."""
    if attr_type == "Bool":
        return Sdf.ValueTypeNames.Bool
    if attr_type in ("Int", "Long"):
        return Sdf.ValueTypeNames.Int
    if attr_type in ("Float", "Double"):
        return Sdf.ValueTypeNames.Float
    if attr_type == "Rgb":
        return Sdf.ValueTypeNames.Color3f
    if attr_type == "Vec2f":
        return Sdf.ValueTypeNames.Float2
    if attr_type == "Vec3f":
        return Sdf.ValueTypeNames.Float3
    if attr_type == "String":
        return Sdf.ValueTypeNames.Asset if is_file else Sdf.ValueTypeNames.String
    if attr_type == "IntVector":
        return Sdf.ValueTypeNames.IntArray
    if attr_type == "StringVector":
        return Sdf.ValueTypeNames.StringArray
    return None


def _parmValue(parm_tuple, attr_type):
    """Parameter value as the Python/Gf value USD expects for attr_type. Enum menus hold the menu
    index; the rdl2 enum value is read from the parm's "moonray::enum" tag."""
    values = parm_tuple.eval()
    if attr_type == "Bool":
        return bool(values[0])
    if attr_type in ("Int", "Long"):
        enum = parm_tuple.parmTemplate().tags().get("moonray::enum")
        return int(enum.split(",")[int(values[0])]) if enum else int(values[0])
    if attr_type in ("Float", "Double"):
        return float(values[0])
    if attr_type == "Rgb":
        return Gf.Vec3f(*values)
    if attr_type == "Vec2f":
        return Gf.Vec2f(*values)
    if attr_type == "Vec3f":
        return Gf.Vec3f(*values)
    if attr_type == "String":
        return values[0]
    if attr_type == "IntVector":
        return [int(v) for v in values]
    if attr_type == "StringVector":
        return values[0].split()
    return None


def _classAttributes(node, prefix):
    """(attribute, parm tuple, rdl2 type, is file) for the parms of one class, from their tags."""
    for parm_tuple in node.parmTuples():
        tags = parm_tuple.parmTemplate().tags()
        attribute = tags.get("moonray::attribute")
        # exact name: CookieLightFilter must not pick up CookieLightFilter_v2's parameters
        if attribute and parm_tuple.name() == "%s_%s" % (prefix, attribute):
            yield (attribute, parm_tuple, tags["moonray::type"], tags.get("moonray::file") == "1")


def _authorClassAttributes(node, prim, prefix, skip=(), namespace="moonray:"):
    """Author <namespace><attribute> for every changed parameter of one class. A parameter with a
    "set_<parm>" toggle is authored when the toggle is on (its default is an "unset" sentinel)."""
    for attribute, parm_tuple, attr_type, is_file in _classAttributes(node, prefix):
        toggle = node.parm("set_" + parm_tuple.name())
        if attribute in skip or (not toggle.eval() if toggle else parm_tuple.isAtDefault()):
            continue
        value_type = _sdfType(attr_type, is_file)
        if value_type is not None:
            _authorValue(prim, namespace + attribute, _parmValue(parm_tuple, attr_type), value_type)


def _setTransform(node, prim):
    xform = UsdGeom.Xformable(prim)
    xform.ClearXformOpOrder()
    t, r, s = node.parmTuple("t").eval(), node.parmTuple("r").eval(), node.parmTuple("s").eval()
    if any(t):
        xform.AddTranslateOp().Set(Gf.Vec3d(*t))
    if any(r):
        xform.AddRotateXYZOp().Set(Gf.Vec3f(*r))
    if tuple(s) != (1.0, 1.0, 1.0):
        xform.AddScaleOp().Set(Gf.Vec3f(*s))


def _matchingPaths(stage, pattern):
    """Prim paths matching a Houdini primitive pattern, evaluated on the stage being authored
    (evaluating it on the input node would need a second lock on the stage being cooked)."""
    if not pattern.strip():
        return []
    return [str(p) for p in hou.LopSelectionRule(pattern).expandedPaths(stage=stage)]


# ------------------------------------------------------------------------------------------------
# MoonRay Light Filter


def lightFilter(node, stage):
    """A MoonrayLightFilter prim of the chosen class, added to the filters of the matching lights."""
    path = node.evalParm("primpath")
    cls = node.parm("filterclass").evalAsString()
    prim = stage.DefinePrim(path, "MoonrayLightFilter")
    prim.CreateAttribute("moonray:class", Sdf.ValueTypeNames.Token, custom=False).Set(cls)
    _setTransform(node, prim)
    _authorClassAttributes(node, prim, cls, skip=("projector", "light_filters", "texture_map"))
    projector = node.evalParm("%s_projector" % cls) if node.parm("%s_projector" % cls) else ""
    if projector:
        prim.CreateRelationship("moonray:projector", custom=False).SetTargets([Sdf.Path(projector)])
    combined = node.evalParm("%s_light_filters" % cls) if node.parm("%s_light_filters" % cls) else ""
    if combined:
        prim.CreateRelationship("moonray:light_filters", custom=False).SetTargets(
            [Sdf.Path(p) for p in _matchingPaths(stage, combined)])
    for light_path in _matchingPaths(stage, node.evalParm("lights")):
        light = stage.GetPrimAtPath(light_path)
        if light and light.HasAPI(UsdLux.LightAPI):
            UsdLux.LightAPI(light).GetFiltersRel().AddTarget(prim.GetPath())


# ------------------------------------------------------------------------------------------------
# MoonRay Mesh Light


def meshLight(node, stage):
    """A MoonrayMeshLight emitting from the surface of a mesh."""
    path = node.evalParm("primpath")
    light = UsdLux.LightAPI(stage.DefinePrim(path, "MoonrayMeshLight"))
    prim = light.GetPrim()
    prim.CreateAttribute("moonray:class", Sdf.ValueTypeNames.Token, custom=False).Set("MeshLight")
    geometry = node.evalParm("geometry")
    if geometry:
        prim.CreateRelationship("moonray:geometry", custom=False).SetTargets([Sdf.Path(geometry)])
        # MoonRay emits from its own copy of the mesh and refuses geometry that is also rendered
        # ("cannot be referenced in a MeshLight when it is in Layer"): the source is hidden, the
        # light's visible_in_camera shows the emitting surface
        source = stage.GetPrimAtPath(geometry)
        if source and source.IsA(UsdGeom.Imageable):
            UsdGeom.Imageable(source).MakeInvisible()
    light.CreateIntensityAttr().Set(node.evalParm("intensity"))
    light.CreateExposureAttr().Set(node.evalParm("exposure"))
    light.CreateColorAttr().Set(Gf.Vec3f(*node.parmTuple("color").eval()))
    light.CreateNormalizeAttr().Set(bool(node.evalParm("normalize")))
    _authorClassAttributes(node, prim, "MeshLight")


# ------------------------------------------------------------------------------------------------
# MoonRay Geometry Settings


def geometrySettings(node, stage):
    """primvars:moonray:<attribute> overrides on the matching geometry (hdMoonray applies any
    moonray: primvar to the RDL geometry attribute of the same name)."""
    paths = _matchingPaths(stage, node.evalParm("primpattern"))
    for parm_tuple in node.parmTuples():
        tags = parm_tuple.parmTemplate().tags()
        attribute = tags.get("moonray::attribute")
        if not attribute or not node.evalParm("set_" + attribute):
            continue
        attr_type = tags["moonray::type"]
        value_type = _sdfType(attr_type, False)
        value = _parmValue(parm_tuple, attr_type)
        for path in paths:
            primvars = UsdGeom.PrimvarsAPI(stage.GetPrimAtPath(path))
            primvars.CreatePrimvar("moonray:" + attribute, value_type, UsdGeom.Tokens.constant).Set(value)


# ------------------------------------------------------------------------------------------------
# MoonRay Render Settings

# (parm, render var name, sourceName, sourceType, dataType)
AOVS = (
    ("aov_diffuse", "diffuse", "C<RD>.*[LO]", "lpe", "color3f"),
    ("aov_specular", "specular", "C<RG>.*[LO]", "lpe", "color3f"),
    ("aov_mirror", "mirror", "C<RS>.*[LO]", "lpe", "color3f"),
    ("aov_transmission", "transmission", "C<T.>.*[LO]", "lpe", "color3f"),
    ("aov_emission", "emission", "CO", "lpe", "color3f"),
    ("aov_albedo", "albedo", "albedo", "shader", "color3f"),
    ("aov_normal", "N", "N", "raw", "color3f"),
    ("aov_depth", "depth", "depth", "raw", "float"),
    # no cryptomatte preset: through Hydra render buffers (husk, the USD Render ROP) MoonRay's
    # cryptomatte writer (rank layers + manifest) never runs and the buffer holds one channel
)
BEAUTY = ("beauty", "C.*[LO]", "lpe", "color3f")


def _primName(name):
    """A prim-name-safe version of an AOV name."""
    out = "".join(c if c.isalnum() or c == "_" else "_" for c in name)
    return out if out and not out[0].isdigit() else "_" + out


def _renderVar(stage, products_path, name, source_name, source_type, data_type):
    var = UsdRender.Var.Define(stage, "%s/Vars/%s" % (products_path, _primName(name)))
    var.CreateSourceNameAttr().Set(source_name)
    var.CreateSourceTypeAttr().Set(source_type)
    var.CreateDataTypeAttr().Set(data_type)
    var.GetPrim().CreateAttribute("driver:parameters:aov:name", Sdf.ValueTypeNames.String,
                                  custom=False).Set(name)
    return var


def renderSettings(node, stage):
    """RenderSettings + one RenderProduct + RenderVars (beauty, ticked presets, custom LPEs), with
    MoonRay scene variables. Houdini's USD Render ROP and husk use /Render/rendersettings, the
    default path, unless pointed at another one."""
    settings_path = node.evalParm("settingspath")
    settings = UsdRender.Settings.Define(stage, settings_path)
    camera = node.evalParm("camera")
    if camera:
        settings.CreateCameraRel().SetTargets([Sdf.Path(camera)])
    settings.CreateResolutionAttr().Set(Gf.Vec2i(*node.parmTuple("resolution").eval()))
    _authorClassAttributes(node, settings.GetPrim(), "sv", namespace="moonray:sceneVariable:")
    _authorClassAttributes(node, settings.GetPrim(), "dg")  # hdMoonray's own settings

    products_path = settings_path.rsplit("/", 1)[0] + "/Products"
    product = UsdRender.Product.Define(stage, products_path + "/beauty")
    product.CreateProductNameAttr().Set(node.evalParm("picture"))
    variables = [_renderVar(stage, products_path, *BEAUTY)]
    for parm, name, source_name, source_type, data_type in AOVS:
        if node.evalParm(parm):
            variables.append(_renderVar(stage, products_path, name, source_name, source_type, data_type))
    for i in range(1, node.evalParm("custom_aovs") + 1):
        name, lpe = node.evalParm("aov_name%d" % i), node.evalParm("aov_lpe%d" % i)
        if name and lpe:
            variables.append(_renderVar(stage, products_path, name, lpe, "lpe", "color3f"))
    product.CreateOrderedVarsRel().SetTargets([v.GetPath() for v in variables])
    settings.CreateProductsRel().SetTargets([product.GetPath()])
