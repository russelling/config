"""Camera maths (numpy only, no bpy): projection, rays, rotations, the pixel conventions and the three-point pose. The
one place for them: the lineup solve (solve.py), Lidar Track's stages (solve_track/) and the Blender side all use these.

Conventions match Blender's camera: it looks down -Z with +X right and +Y up. Image points are pixels from the
bottom-left corner, y up. A camera is (R, C, f): R maps world directions onto the camera axes (its rows are the
camera's axes in world space), C is the camera centre in world space, f the focal length in pixels.
"""
import numpy as np


def rotation(w):
    """Rotation matrix from a rotation vector (Rodrigues)."""
    theta = np.linalg.norm(w)
    if theta < 1e-12:
        return np.eye(3)
    k = w / theta
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + np.sin(theta) * K + (1 - np.cos(theta)) * K @ K


def rotations(W):
    """(N, 3, 3): rotation() of each rotation vector of W (N, 3), at once."""
    W = np.asarray(W, float).reshape(-1, 3)
    theta = np.sqrt(np.einsum("ij,ij->i", W, W))
    k = W / np.where(theta < 1e-12, 1.0, theta)[:, None]
    K = np.zeros((len(W), 3, 3))
    K[:, 0, 1], K[:, 0, 2], K[:, 1, 2] = -k[:, 2], k[:, 1], -k[:, 0]
    K[:, 1, 0], K[:, 2, 0], K[:, 2, 1] = k[:, 2], -k[:, 1], k[:, 0]
    out = np.eye(3) + np.sin(theta)[:, None, None] * K + (1 - np.cos(theta))[:, None, None] * (K @ K)
    out[theta < 1e-12] = np.eye(3)
    return out


def skew(v):
    return np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])


def project(R, C, f, principal, points):
    """(pixels (N, 2), depth (N,)) of world points; depth is the distance in front of the camera."""
    cam = (points - C) @ R.T
    depth = -cam[:, 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        pixels = principal + f * cam[:, :2] / depth[:, None]
    return pixels, depth


def rays(R, f, principal, pixels):
    """Unit world directions (N, 3) from the camera through pixels: the inverse of project() up to depth."""
    cam = np.c_[(np.asarray(pixels, float).reshape(-1, 2) - principal) / f, -np.ones(len(pixels))]
    world = cam @ R
    return world / np.linalg.norm(world, axis=1)[:, None]


def from_image(xy, height):
    """Pixels from image coordinates (OpenCV, COLMAP with its +0.5 removed: x right, y down, pixel centres on
    whole numbers) to this module's (from the bottom-left corner, y up, pixel centres on halves)."""
    xy = np.asarray(xy, float).reshape(-1, 2)
    return np.c_[xy[:, 0] + 0.5, height - (xy[:, 1] + 0.5)]


def to_image(pixels, height):
    """The inverse of from_image()."""
    pixels = np.asarray(pixels, float).reshape(-1, 2)
    return np.c_[pixels[:, 0] - 0.5, height - pixels[:, 1] - 0.5]


def vanishing(R, f, principal, directions):
    """Homogeneous pixels (M, 3) where world directions vanish (w = 0: at infinity)."""
    c = directions @ R.T
    w = -c[:, 2]
    return np.c_[f * c[:, :2] + principal * w[:, None], w]


def look_at(C, target, up=(0.0, 0.0, 1.0)):
    """R for a camera at C looking at target, rolled so world up is up."""
    forward = target - C
    forward = forward / np.linalg.norm(forward)
    up = np.asarray(up, float)
    if abs(forward @ up) > 0.99:
        up = np.array([0.0, 1.0, 0.0])
    right = np.cross(forward, up)
    right /= np.linalg.norm(right)
    return np.array([right, np.cross(right, forward), -forward])


def rotvec(R):
    """Rotation vector (axis * angle) of a rotation matrix."""
    w = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
    n = np.linalg.norm(w)
    angle = np.arctan2(n / 2, (np.trace(R) - 1) / 2)          # not arccos of the trace: that loses a small angle in
    if angle < 1e-12:                                          # a matrix read from Blender (single precision), 0.02 deg
        return np.zeros(3)
    if n < 1e-9:                                               # ~180 degrees: axis from the symmetric part
        axis = np.sqrt(np.maximum(np.diag(R) + 1, 0) / 2)
        return axis / np.linalg.norm(axis) * angle
    return w / n * angle


def rotvecs(R):
    """(N, 3): rotvec() of each rotation of R (N, 3, 3), at once."""
    R = np.asarray(R, float).reshape(-1, 3, 3)
    w = np.stack([R[:, 2, 1] - R[:, 1, 2], R[:, 0, 2] - R[:, 2, 0], R[:, 1, 0] - R[:, 0, 1]], axis=1)
    n = np.sqrt(np.einsum("ij,ij->i", w, w))
    angle = np.arctan2(n / 2, (R[:, 0, 0] + R[:, 1, 1] + R[:, 2, 2] - 1) / 2)
    axis = np.sqrt(np.maximum(np.diagonal(R, axis1=1, axis2=2) + 1, 0) / 2)   # ~180 degrees: from the symmetric part
    half = n < 1e-9
    out = w / np.where(half, 1.0, n)[:, None] * angle[:, None]
    out[half] = axis[half] / np.linalg.norm(axis[half], axis=1, keepdims=True) * angle[half, None]
    out[angle < 1e-12] = 0.0
    return out


def second_differences(R, C):
    """(rotation (F - 2, 3) radians, centre (F - 2, 3)): the change of motion at each frame with one either side, [1,
    -2, 1] over three frames: of the centres, and of the turns from each frame to the next (rotation vectors)."""
    C = np.asarray(C, float)
    if len(R) < 2:
        return np.zeros((0, 3)), C[:-2] - 2 * C[1:-1] + C[2:]
    R = np.asarray(R, float)
    rel = rotvecs(R[1:] @ R[:-1].transpose(0, 2, 1))
    return rel[1:] - rel[:-1], C[:-2] - 2 * C[1:-1] + C[2:]


def p3p(X, rays):
    """Cameras (R, C) that see world points X (3, 3) along unit rays (3, 3) in camera space: up to four (Grunert's
    solution, as reviewed by Haralick et al. 1994)."""
    a2, b2, c2 = (np.sum((X[i] - X[k]) ** 2) for i, k in ((1, 2), (0, 2), (0, 1)))
    if min(a2, b2, c2) < 1e-12:
        return []
    ca, cb, cg = rays[1] @ rays[2], rays[0] @ rays[2], rays[0] @ rays[1]
    p, q = (a2 - c2) / b2, (a2 + c2) / b2
    quartic = [(p - 1) ** 2 - 4 * c2 / b2 * ca ** 2,
               4 * (p * (1 - p) * cb - (1 - q) * ca * cg + 2 * c2 / b2 * ca ** 2 * cb),
               2 * (p ** 2 - 1 + 2 * p ** 2 * cb ** 2 + 2 * (b2 - c2) / b2 * ca ** 2 - 4 * q * ca * cb * cg
                    + 2 * (b2 - a2) / b2 * cg ** 2),
               4 * (-p * (1 + p) * cb + 2 * a2 / b2 * cg ** 2 * cb - (1 - q) * ca * cg),
               (1 + p) ** 2 - 4 * a2 / b2 * cg ** 2]
    if not np.all(np.isfinite(quartic)) or abs(quartic[0]) < 1e-15:
        return []
    cameras = []
    for v in np.roots(quartic):                                 # v = s3 / s1, u = s2 / s1 (distances along the rays)
        if abs(v.imag) > 1e-6 * max(1.0, abs(v)) or v.real <= 0:
            continue
        v = v.real
        den = 2 * (cg - v * ca)
        if abs(den) < 1e-12:
            continue
        u = ((p - 1) * v * v - 2 * p * cb * v + 1 + p) / den
        d = 1 + u * u - 2 * u * cg
        if u <= 0 or d <= 1e-12:
            continue
        s1 = np.sqrt(c2 / d)
        Q = rays * np.array([s1, u * s1, v * s1])[:, None]       # the points in camera space
        pm, qm = X.mean(0), Q.mean(0)
        U, _S, Vt = np.linalg.svd((X - pm).T @ (Q - qm))
        R = Vt.T @ np.diag([1.0, 1.0, np.linalg.det(Vt.T @ U.T)]) @ U.T
        cameras.append((R, pm - R.T @ qm))
    return cameras
