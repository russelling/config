"""Lidar Track's stages, with no bpy, arrays in and out (docs/designs/lidar-track.md, docs/designs/solve-split.md):

    track       spots cast on the lidar, followed both ways between lineups, each frame solved; the adjustments
    frame_pose  one frame's camera from its spots (RANSAC over three-point poses, then a robust fit)
    warp        a spot refined against its reference patch, warped through its lidar plane
    bundle      the adjustments' solver (camera poses, spots sliding on the lidar)
    refine      the Refine stage: every spot looked for on the frames round its own, the cameras adjusted, in rounds
    bumps       the Patch stage: jumps the plate doesn't call for, smoothed
    steady      positions steadied within what the plate can resolve
    review      the solve's numbers: flags, jitter, the verdict and next steps; the solve file's marker labels
    follow      one point followed along the plate (Track on a pin)
    plates      the plate sequence read for tracking
    workspace   every path and name, the lock and the run files, the words the engine and the app share
    jobs        child processes and worker threads, polled

Camera maths (projection, rays, pixel conventions) is camera_math.py's.
"""
