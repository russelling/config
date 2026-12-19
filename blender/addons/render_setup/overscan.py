"""Overscan arithmetic (pure; no bpy). Design: docs/designs/render-setup-overscan.md, Decision 2.

Every 4-tuple of sides is in the order of `SIDES`. `W`, `H` is the frame area in render pixels, `L`, `R`, `T`, `B`
the overscan in pixels and `ax`, `ay` the render's pixel aspect.
"""
SIDES = ("left", "right", "top", "bottom")


def side_percents(all_sides, overrides):
    """(l, r, t, b) percents: each side's override, or `all_sides` where the override is None."""
    return tuple(all_sides if value is None else value for value in overrides)


def frame_size(resolution_x, resolution_y, percentage):
    """(W, H): the picture a render without overscan has, rounded down as Blender does."""
    return resolution_x * percentage // 100, resolution_y * percentage // 100


def side_pixels(W, H, percents):
    """(L, R, T, B): left and right in percent of `W`, top and bottom of `H`, rounded to the nearest pixel."""
    return tuple(int(size * percent / 100 + 0.5) for size, percent in zip((W, W, H, H), percents))


def fit_size(sensor_fit, w, h, ax, ay):
    """The dimension Blender measures sensor size and shift against, in horizontal pixels."""
    vertical = h * ay / ax
    if sensor_fit == "HORIZONTAL":
        return w
    if sensor_fit == "VERTICAL":
        return vertical
    return max(w, vertical)


def camera_values(sensor_fit, W, H, sides, ax, ay, sensor_width, sensor_height, shift_x, shift_y):
    """The camera values that keep the frame area where it is inside the picture widened by `sides`."""
    L, R, T, B = sides
    F = fit_size(sensor_fit, W, H, ax, ay)
    F2 = fit_size(sensor_fit, W + L + R, H + T + B, ax, ay)
    return {"sensor_width": sensor_width * F2 / F, "sensor_height": sensor_height * F2 / F,
            "shift_x": (shift_x * F + (R - L) / 2) / F2,
            "shift_y": (shift_y * F + (T - B) / 2 * ay / ax) / F2}


def windows(W, H, sides):
    """((x, y), (0, 0, W, H)): the EXR data window origin and the display window."""
    L, _, T, _ = sides
    return (-L, -T), (0, 0, W, H)
