"""What each pass id means per engine: the single source for both engine modules (pure, no bpy)."""
from dataclasses import dataclass, field
from math import ceil


@dataclass(frozen=True)
class CyclesPass:
    """One Cycles pass: `attr` is the view layer flag (on `vl.cycles` when `on_cycles`).

    `sockets` are the Render Layers outputs it adds; None for Cryptomatte (see `crypto_sockets`).
    """
    attr: str
    on_cycles: bool
    sockets: tuple[str, ...] | None


@dataclass(frozen=True)
class VRayPass:
    """One V-Ray pass: channel node type, settings keyed "<plugin>.<property>", optional source node.

    The plugin of each setting is the channel node's or the source node's. The channel's name and, for
    Cryptomatte, `num_level` are set by the engine module.
    """
    node: str
    settings: dict = field(default_factory=dict)
    source: str | None = None
    source_output: str | None = None


def crypto_sockets(prefix, depth):
    """Render Layers sockets of one Cryptomatte type: `CryptoObject00`, `01`, ... (ceil(depth / 2) of them)."""
    return tuple(f"{prefix}{i:02d}" for i in range(ceil(depth / 2)))


def _cycles(attr, *sockets, on_cycles=False):
    return CyclesPass(attr, on_cycles, sockets or None)


def _lighting_passes(kind, label):
    return {f"{kind}_{k}": _cycles(f"use_pass_{kind}_{k}", f"{label} {k.title()}")
            for k in ("direct", "indirect", "color")}


CYCLES = {
    **_lighting_passes("diffuse", "Diffuse"),
    **_lighting_passes("glossy", "Glossy"),
    **_lighting_passes("transmission", "Transmission"),
    "volume_direct": _cycles("use_pass_volume_direct", "Volume Direct", on_cycles=True),
    "volume_indirect": _cycles("use_pass_volume_indirect", "Volume Indirect", on_cycles=True),
    "emission": _cycles("use_pass_emit", "Emission"),
    "environment": _cycles("use_pass_environment", "Environment"),
    "crypto_object": _cycles("use_pass_cryptomatte_object"),
    "crypto_material": _cycles("use_pass_cryptomatte_material"),
    "p_world": _cycles("use_pass_position", "Position"),
    "depth": _cycles("use_pass_z", "Depth"),
    "ao": _cycles("use_pass_ambient_occlusion", "Ambient Occlusion"),
    "motion": _cycles("use_pass_vector", "Vector"),
}

# Motion vectors are written the same way from both engines: X, Y = how many pixels the surface moves from this
# frame to the next, +X right, +Y up; Z = 0 (design, Decision 16). V-Ray's Velocity channel is exported over
# frame -> frame + 1 while motion blur is off. Cycles' Vector pass holds (previous - current) in X, Y and
# (current - next) in Z, W, so Apply converts it: (-Z, -W, 0).
MOTION = "motion"

# Cryptomatte prefix per pass id: Cycles' socket names and, for both engines, the File Output item names
# (`CryptoObject00`, ...) that the Cryptomatte metadata name refers to (Decisions 3 and 14).
CRYPTO_PREFIX = {"crypto_object": "CryptoObject", "crypto_material": "CryptoMaterial"}
CRYPTO = frozenset(CRYPTO_PREFIX)

# V-Ray channel names are `RS_<pass id>`; V-Ray names the Blender pass after the channel.
VRAY_CHANNEL_PREFIX = "RS_"


def vray_crypto_levels(depth):
    """`num_level` for a V-Ray Cryptomatte channel that delivers `depth` ranks into Blender.

    V-Ray for Blender registers (num_level + 1) // 2 passes and fills pass k from V-Ray layer k, but V-Ray's
    layer 0 is a filtered preview and the rank pairs start at layer 1 (Appendix A3). So ceil(depth / 2) rank
    layers need num_level >= 2 * ceil(depth / 2) + 1.
    """
    return 2 * ceil(depth / 2) + 1


def vray_crypto_sockets(pass_id, depth):
    """V-Ray Render Layers sockets holding ranks 0..depth-1, in rank order: `CryptoObject_RS_crypto_object01`, ...

    Socket `...00` (the preview layer) is never written. Socket NN becomes File Output item `CryptoObject<NN-1>`.
    """
    base = f"{CRYPTO_PREFIX[pass_id]}_{VRAY_CHANNEL_PREFIX}{pass_id}"
    return tuple(f"{base}{i:02d}" for i in range(1, ceil(depth / 2) + 1))


def _extra_tex(more=None):
    """A fresh settings dict per pass for the ExtraTex channel (plus `more`)."""
    return {"RenderChannelExtraTex.filtering": False, "RenderChannelExtraTex.consider_for_aa": False,
            "RenderChannelExtraTex.force_32_bit_output": True, **(more or {})}


VRAY = {
    "lighting": VRayPass("VRayNodeRenderChannelLighting"),
    "gi": VRayPass("VRayNodeRenderChannelGI"),
    "reflection": VRayPass("VRayNodeRenderChannelReflection"),
    "refraction": VRayPass("VRayNodeRenderChannelRefraction"),
    "specular": VRayPass("VRayNodeRenderChannelSpecular"),
    "sss": VRayPass("VRayNodeRenderChannelSSS"),
    "self_illumination": VRayPass("VRayNodeRenderChannelSelfIllumination"),
    "caustics": VRayPass("VRayNodeRenderChannelCaustics"),
    "atmosphere": VRayPass("VRayNodeRenderChannelAtmosphericEffects"),
    "background": VRayPass("VRayNodeRenderChannelBackground"),
    "crypto_object": VRayPass("VRayNodeRenderChannelCryptomatte", {"RenderChannelCryptomatte.id_type": "0"}),
    "crypto_material": VRayPass("VRayNodeRenderChannelCryptomatte", {"RenderChannelCryptomatte.id_type": "1"}),
    "p_world": VRayPass("VRayNodeRenderChannelExtraTex", _extra_tex(), "VRayNodeTexSampler", "point"),
    "p_object": VRayPass("VRayNodeRenderChannelExtraTex", _extra_tex(), "VRayNodeTexSampler", "pointObject"),
    # Real camera distances: no remapping to 0-1, no clamp, unfiltered like the position passes (evidence A2).
    "depth": VRayPass("VRayNodeRenderChannelZDepth", {
        "RenderChannelZDepth.depth_raw": True, "RenderChannelZDepth.depth_clamp": False,
        "RenderChannelZDepth.depth_from_camera": False, "RenderChannelZDepth.filtering": False}),
    "ao": VRayPass("VRayNodeRenderChannelExtraTex", _extra_tex({"TexDirt.radius": 1.0}),
                   "VRayNodeTexDirt", "Color"),
    # Real pixel distances: not divided by a maximum, not clamped to -1..1, unfiltered, no Z.
    "motion": VRayPass("VRayNodeRenderChannelVelocity", {
        "RenderChannelVelocity.clamp_velocity": False, "RenderChannelVelocity.max_velocity": 1.0,
        "RenderChannelVelocity.ignore_z": True, "RenderChannelVelocity.filtering": False}),
}

ENGINE_PASSES = {"CYCLES": set(CYCLES), "VRAY": set(VRAY)}

# Written to every file first: (EXR layer name, Render Layers socket).
ALWAYS = {"beauty": ("rgba", "Image"), "utility": ("alpha", "Alpha")}
