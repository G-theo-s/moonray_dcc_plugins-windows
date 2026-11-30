# Copyright 2026 theo-s | Gramoria
# SPDX-License-Identifier: Apache-2.0
"""Tab menu and shelf tools for MoonRay in Houdini (Solaris)."""

import hou
import voptoolutils

RENDER_CONTEXT = "moonray"
# what a MoonRay material builder's tab menu offers: MoonRay shaders (render mask "moonray") and
# Houdini's utility / subnet nodes, like the Karma and MaterialX builders
BUILDER_TAB_MASK = "moonray {} {}".format(voptoolutils.UTILITY_NODES, voptoolutils.SUBNET_NODES)
SURFACE = "Vop::DW_MOONRAY::DwaBaseMaterial::1"
_SURFACE_PARM_TYPE = 24       # subnetconnector parmtype: surface shader
_DISPLACEMENT_PARM_TYPE = 25  # subnetconnector parmtype: displacement shader


def _output(subnet, name, label, parm_type, position):
    connector = subnet.createNode("subnetconnector", name + "_output")
    connector.setParms({"parmname": name, "parmlabel": label, "parmtype": parm_type,
                        "connectorkind": 1, "useasparmdefiner": 0})
    connector.setPosition(position)
    return connector


def setupMaterialBuilder(subnet):
    """Turn a VOP subnet into a MoonRay material builder.

    Its tab menu offers MoonRay shaders, it authors the "moonray" render context, and it starts
    with a DwaBaseMaterial wired to the surface output plus an empty displacement output.
    """
    group = subnet.parmTemplateGroup()
    folder = hou.FolderParmTemplate("moonray_builder", "MoonRay Material Builder",
                                    folder_type=hou.folderType.Collapsible,
                                    tags={"sidefx::shader_isparm": "0"})
    mask = hou.properties.parmTemplate("op", "tabmenumask")
    mask.setDefaultValue([BUILDER_TAB_MASK])
    context = hou.properties.parmTemplate("vopui", "shader_rendercontextname")
    context.setDefaultValue([RENDER_CONTEXT])
    force_children = hou.properties.parmTemplate("vopui", "shader_forcechildren")
    force_children.setDefaultValue(1)
    for template in (mask, context, force_children):
        folder.addParmTemplate(template)
    group.append(folder)
    subnet.setParmTemplateGroup(group)

    for child in subnet.children():
        if child.type().name() == "suboutput":
            child.destroy()
        elif child.type().name() == "subinput":
            child.setName("inputs")
            child.setPosition(hou.Vector2(-4.5, 0.0))
    surface = subnet.createNode(SURFACE, "dwa_base_material")
    surface.setInputGroupExpanded(None, False)
    surface.setPosition(hou.Vector2(-0.3, 0.0))
    _output(subnet, "surface", "Surface", _SURFACE_PARM_TYPE, hou.Vector2(2.5, 0.0)).setInput(0, surface, 0)
    _output(subnet, "displacement", "Displacement", _DISPLACEMENT_PARM_TYPE, hou.Vector2(2.5, -2.4))
    subnet.setMaterialFlag(True)
    return subnet


def createMaterialBuilder(kwargs):
    """Tab menu tool: a MoonRay material builder where the user placed it."""
    subnet = voptoolutils.genericTool(kwargs, "subnet", "moonraymaterial")
    return setupMaterialBuilder(subnet)


# ------------------------------------------------------------------------------------------------
# Solaris (LOP) tools

RENDER_SETTINGS = "moonray::rendersettings::1.0"
RENDERER = "HdMoonrayRendererDebugPlugin"
DOCS_URL = "https://docs.openmoonray.org/user-reference/tools/hydra/hdmoonray-houdini/"


def createRenderSetup(kwargs):
    """MoonRay render setup, like Karma's: MoonRay Render Settings followed by a USD Render ROP
    that renders them with MoonRay."""
    import loptoolutils

    settings = loptoolutils.genericTool(kwargs, RENDER_SETTINGS, "moonray_settings")
    rop = settings.parent().createNode("usdrender_rop", "render_moonray")
    rop.setInput(0, settings)
    rop.parm("renderer").set(RENDERER)
    rop.parm("rendersettings").set(settings.evalParm("settingspath"))
    rop.setPosition(settings.position() + hou.Vector2(0, -1.2))
    settings.setDisplayFlag(True)
    return settings, rop


def createMaterialLibrary(kwargs):
    """A Material Library whose tab menu offers MoonRay shaders, holding one MoonRay material."""
    import loptoolutils

    library = loptoolutils.genericTool(kwargs, "materiallibrary", "moonray_materials")
    library.parm("tabmenumask").set(library.evalParm("tabmenumask") + " " + RENDER_CONTEXT)
    setupMaterialBuilder(library.createNode("subnet", "moonraymaterial"))
    return library


def createNode(kwargs, node_type, name):
    """Shelf tool: one MoonRay LOP at the end of the current Solaris network."""
    import loptoolutils

    return loptoolutils.genericTool(kwargs, node_type, name)


def openDocs():
    hou.ui.showInHelpBrowser(DOCS_URL)
