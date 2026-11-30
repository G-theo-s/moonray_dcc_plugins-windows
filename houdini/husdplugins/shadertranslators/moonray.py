# Copyright 2026 theo-s | Gramoria
# SPDX-License-Identifier: Apache-2.0
"""MoonRay shader translator for Solaris.

Translates MoonRay shader nodes (VOP render mask "moonray") to USD exactly like Houdini's default
translator, except ramps: a MoonRay ramp has one interpolation per knot, so the basis is authored
as a token array, one entry per knot. The default translator writes a single token (the first
knot's basis) and every other knot would lose its interpolation.
"""

import hou
from pxr import Sdf, UsdShade

from husd import shaderutils
from husd.shadertranslator import RampParmTranslator, ShaderTranslator, ShaderTranslatorHelper

_BASIS_NAMES = {
    hou.rampBasis.Constant: "constant",
    hou.rampBasis.Linear: "linear",
    hou.rampBasis.CatmullRom: "catmull-rom",
    hou.rampBasis.MonotoneCubic: "monotonecubic",
    hou.rampBasis.Bezier: "bezier",
    hou.rampBasis.BSpline: "bspline",
    hou.rampBasis.Hermite: "hermite",
}


class MoonRayRampParmTranslator(RampParmTranslator):
    """Ramp parameter -> USD inputs, with a per-knot basis array."""

    def createBasisAttrib(self, usd_shader):
        return shaderutils.createUsdInputAttrib(usd_shader, self.basisAttribName(),
                                                Sdf.ValueTypeNames.TokenArray)

    def rampBasisValue(self, ramp_val):
        return [_BASIS_NAMES.get(basis, "linear") for basis in ramp_val.basis()]

    def setCustomDataOnAttrib(self, usd_attrib):
        shaderutils.usdSetRampComponentsInfoOnAttrib(
            usd_attrib,
            UsdShade.Tokens.inputs + self.attribName(),
            True,
            UsdShade.Tokens.inputs + self.basisAttribName(),
            UsdShade.Tokens.inputs + self.keysAttribName(),
            UsdShade.Tokens.inputs + self.valuesAttribName())


class MoonRayShaderTranslatorHelper(ShaderTranslatorHelper):
    def rampParameterTranslator(self, parm_tuple):
        return MoonRayRampParmTranslator(parm_tuple)


class MoonRayShaderTranslator(ShaderTranslator):
    def matchesRenderMask(self, render_mask):
        return render_mask == "moonray"

    def shaderTranslatorHelper(self, translator_id, usd_stage, usd_material_path, usd_time_code):
        return MoonRayShaderTranslatorHelper(translator_id, usd_stage, usd_material_path, usd_time_code)


_translator = MoonRayShaderTranslator()


def usdShaderTranslator():
    return _translator
