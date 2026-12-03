# Shared Tools

Gizmos and `.nk` snippets that show up in Nuke under

    Buffalo VFX > Shared Tools

on the left Nodes toolbar, which also makes every one of them findable from
the Tab menu. Built by `../tools/shared_toolsets.py`.

## Adding a tool

Drop the `.gizmo` or `.nk` file into the folder that matches **what it
does** — `Grain`, `Keying`, `Lens`, `Light`, `Color`, `CG`, and so on. Make
a new folder if none of them fit. Then, in Nuke:

    Buffalo VFX > Rescan Shared Tools

and it is there. No code to edit, no restart. The folder tree *is* the menu
tree, so the way to tidy the menu is to tidy the folder.

## studio/ and vendor/ — which one?

    studio/   our own work. Tracked in git and PUBLISHED: this repo is
              public (github.com/russelling/config).
    vendor/   anything written by someone outside the studio, and anything
              licensed or bought. Gitignored — it stays on the share.

**If you are not certain, use `vendor/`.** Publishing someone else's gizmo
is hard to undo; moving a file from `vendor/` to `studio/` later is a drag
and drop.

Artists never see these two names. The menu merges them, so a tool in
`studio/Lens/` and a tool in `vendor/Lens/` both land under
`Shared Tools > Lens`. If the same name exists on both sides, `studio/`
wins and the clash is printed to the Script Editor.

## What is left out

Set by `SKIP_DIRS` / `SKIP_FILES` in `shared_toolsets.py`:

  * `cattery/` — models need their `.cat` files and Cattery set-up
  * `plugins/` — compiled plugins and Python callbacks, not pasteable
  * `nubridge*` — an application, not a tool
  * `icons/`, `__pycache__/`, `archive/`
  * Nuke preference files (`preferences*.nk`) and autosaves

Only `.gizmo` and `.nk` are listed at all, so installers and archives
(`.dmg`, `.zip`, `.tgz`) are invisible here. Those live in
`repo/installers/nuke/`, which is also where the 396 MB `archive/` and the
Nuke installers stayed when the tools moved here — see
`STUDIO_SHARED_TOOLS_IN_CONFIG_2026_11_30`.

## How a tool reaches the script

It is **pasted**, not loaded from a plugin path. The script carries its own
copy, so it opens and renders on a Deadline worker that cannot see the
share. A `.gizmo` is pasted as a Group: same nodes, same knobs,
self-contained.

The trade-off is the one that matters when you change something here:
**updating a gizmo on the share does not update scripts that already used
it.** Those carry the copy they were pasted with.

A `.nk` that is a whole saved script has its `Root` block and window layout
stripped before pasting — otherwise it would overwrite the shot's format,
fps, frame range and OCIO settings, and rearrange the artist's panels.
