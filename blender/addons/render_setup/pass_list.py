"""The list of passes Apply writes, as the dialog's Show passes button shows it (design Decision 20). No bpy import:
works on the File Output nodes it is given, which Apply has just built, so the list is what will be written."""
import re

from .passes import CRYPTO_PREFIX

_CRYPTO = re.compile(rf"({'|'.join(CRYPTO_PREFIX.values())})\d\d")


def short(names):
    """`names` with each Cryptomatte's numbered layers as one entry: `CryptoObject (3 layers)`."""
    found = {}
    for name in names:
        crypto = _CRYPTO.fullmatch(name)
        key = crypto.group(1) if crypto else name
        found[key] = found.get(key, 0) + 1
    return [f"{key} ({count} layer{'' if count == 1 else 's'})" if key in CRYPTO_PREFIX.values() else key
            for key, count in found.items()]


def groups(nodes, prefix):
    """[([render layer, ...], {kind: [pass, ...]}), ...] from the File Output nodes `<prefix><render layer> <kind>`.
    Render layers that write the same passes share one entry."""
    layers = {}
    for node in nodes:
        layer, kind = node.name[len(prefix):].rsplit(" ", 1)
        layers.setdefault(layer, {})[kind] = short([item.name for item in node.file_output_items])
    found = []
    for layer, files in layers.items():
        same = next((names for names, other in found if other == files), None)
        if same is None:
            found.append(([layer], files))
        else:
            same.append(layer)
    return found
