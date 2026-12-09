#!/usr/bin/env python3
"""Git clean filter for Structurize .blueprint files: normalise volatile metadata.

When a building is rescanned or a blueprint file is renamed, Structurize/MineColonies
rewrites some fields even though the building has not changed:

  - lastUpdateTick, lastPlayerTick   world tick of the last update   -> 0
  - name (root tag)                  path the blueprint was saved as -> file name
  - path (any *.blueprint string)    path the blueprint was saved as -> file name

Structurize sets a blueprint's name and path from where it finds the file when it loads
it, so the stored values are only labels. Using the bare file name matches the official
MineColonies packs (for example name and path "blacksmith1.blueprint").

Git runs this filter when it reads a blueprint into the index (`git add`, `git status`),
so a file whose only changes are these fields counts as unchanged. The file on disk is
not touched. Input that can't be parsed passes through byte for byte.

Usage: python3 tools/blueprint_clean.py [PATH] < in.blueprint > out.blueprint
PATH (git passes it as %f) gives the file name to store; without it, the existing
values are reduced to their file name.

Setup (once per clone):
    git config filter.blueprint.clean "python3 tools/blueprint_clean.py %f"
    # .gitattributes: *.blueprint diff=blueprint filter=blueprint

No third-party dependencies (Python 3.8+).
"""
import gzip
import io
import struct
import sys

ZERO_LONGS = {'lastUpdateTick', 'lastPlayerTick'}


# ---------------------------------------------------------------- NBT (lossless)

class Reader:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def take(self, n):
        b = self.data[self.pos:self.pos + n]
        if len(b) != n:
            raise EOFError('truncated NBT data')
        self.pos += n
        return b

    def num(self, fmt):
        return struct.unpack('>' + fmt, self.take(struct.calcsize('>' + fmt)))[0]

    def string(self):
        return self.take(self.num('H'))  # raw bytes: re-written exactly as read

    def payload(self, t):
        if t in (1, 2, 3, 4, 5, 6):
            return self.take((1, 2, 4, 8, 4, 8)[t - 1])  # raw bytes
        if t == 7:
            n = self.num('i')
            return n, self.take(n)
        if t == 8:
            return self.string()
        if t == 9:
            et, n = self.num('b'), self.num('i')
            return et, [self.payload(et) for _ in range(n)]
        if t == 10:
            out = []  # list of (type, name, value) to keep the original order
            while True:
                tt = self.num('b')
                if tt == 0:
                    return out
                out.append([tt, self.string(), self.payload(tt)])
        if t == 11:
            n = self.num('i')
            return n, self.take(4 * n)
        if t == 12:
            n = self.num('i')
            return n, self.take(8 * n)
        raise ValueError('unknown NBT tag type %r' % t)


def write(out, t, v):
    if t in (1, 2, 3, 4, 5, 6):
        out.write(v)
    elif t in (7, 11, 12):
        out.write(struct.pack('>i', v[0]))
        out.write(v[1])
    elif t == 8:
        out.write(struct.pack('>H', len(v)))
        out.write(v)
    elif t == 9:
        et, items = v
        out.write(struct.pack('>bi', et, len(items)))
        for item in items:
            write(out, et, item)
    elif t == 10:
        for tt, name, value in v:
            out.write(struct.pack('>bH', tt, len(name)))
            out.write(name)
            write(out, tt, value)
        out.write(b'\x00')


# ---------------------------------------------------------------- normalisation

def base_name(s):
    return s.replace('\\', '/').rsplit('/', 1)[-1]


def normalise(t, v, file_name, root=False):
    """Edit the tree in place."""
    if t == 9 and v[0] in (9, 10):
        for item in v[1]:
            normalise(v[0], item, file_name)
    elif t == 10:
        for entry in v:
            tt, name, value = entry
            key = name.decode('utf-8', 'replace')
            if tt == 4 and key in ZERO_LONGS:
                entry[2] = bytes(8)
            elif tt == 8 and ((root and key == 'name') or
                              (key == 'path' and value.decode('utf-8', 'replace').endswith('.blueprint'))):
                entry[2] = (file_name or base_name(value.decode('utf-8', 'replace'))).encode('utf-8')
            else:
                normalise(tt, value, file_name)


def encode(t, name, tree):
    out = io.BytesIO()
    out.write(struct.pack('>bH', t, len(name)))
    out.write(name)
    write(out, t, tree)
    return out.getvalue()


def clean(raw, file_name=None):
    try:
        nbt = gzip.decompress(raw)
        r = Reader(nbt)
        t, name = r.num('b'), r.string()
        if t != 10:
            return raw
        tree = r.payload(t)
        if encode(t, name, tree) != nbt:
            return raw  # round trip not exact: don't risk changing anything
        normalise(t, tree, file_name, root=True)
        cleaned = encode(t, name, tree)
    except Exception:  # never break `git add`: store the file as is
        return raw
    if cleaned == nbt:
        return raw  # nothing to change: keep the original bytes
    # mtime=0 so the same content always compresses to the same bytes.
    return gzip.compress(cleaned, compresslevel=9, mtime=0)


def main():
    file_name = base_name(sys.argv[1]) if len(sys.argv) > 1 else None
    sys.stdout.buffer.write(clean(sys.stdin.buffer.read(), file_name))


if __name__ == '__main__':
    main()
