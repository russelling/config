#!/bin/bash
# Find the Python bundled with Flow Production Tracking Desktop on Linux,
# regardless of version or install layout. Mirrors python_darwin.sh.
for dir in /opt/Shotgun/Python3/bin /opt/Shotgun/Python/bin; do
    [ -d "$dir" ] || continue
    PYTHON=$(find "$dir" -maxdepth 1 -name "python3*" ! -name "*config*" ! -name "*-config" | sort -V | tail -1)
    [ -n "$PYTHON" ] && exec "$PYTHON" "$@"
done
echo "python_linux.sh: no FPTR Desktop Python found under /opt/Shotgun" >&2
exit 1
