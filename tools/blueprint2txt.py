#!/usr/bin/env python3
"""Convert a Structurize / MineColonies .blueprint file to diff-friendly text.

Used as a git textconv driver:
    git config diff.blueprint.textconv "python3 /path/to/blueprint2txt.py"
    echo '*.blueprint diff=blueprint' >> .gitattributes

No third-party dependencies (Python 3.8+).
"""
import gzip
import io
import struct
import sys

# ---------------------------------------------------------------- NBT reader

TAG_NAMES = {1: 'byte', 2: 'short', 3: 'int', 4: 'long', 5: 'float', 6: 'double',
             7: 'byte[]', 8: 'string', 9: 'list', 10: 'compound', 11: 'int[]', 12: 'long[]'}


class Tag:
    __slots__ = ('type', 'value')

    def __init__(self, t, v):
        self.type, self.value = t, v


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
        size = struct.calcsize('>' + fmt)
        return struct.unpack('>' + fmt, self.take(size))[0]

    def string(self):
        return self.take(self.num('H')).decode('utf-8', 'replace')

    def payload(self, t):
        if t == 1: return self.num('b')
        if t == 2: return self.num('h')
        if t == 3: return self.num('i')
        if t == 4: return self.num('q')
        if t == 5: return self.num('f')
        if t == 6: return self.num('d')
        if t == 7:
            return list(struct.unpack('>%db' % (n := self.num('i')), self.take(n)))
        if t == 8: return self.string()
        if t == 9:
            et, n = self.num('b'), self.num('i')
            return (et, [self.payload(et) for _ in range(n)])
        if t == 10:
            out = {}
            while True:
                tt = self.num('b')
                if tt == 0:
                    return out
                k = self.string()
                out[k] = Tag(tt, self.payload(tt))
        if t == 11:
            n = self.num('i')
            return list(struct.unpack('>%di' % n, self.take(4 * n)))
        if t == 12:
            n = self.num('i')
            return list(struct.unpack('>%dq' % n, self.take(8 * n)))
        raise ValueError('unknown NBT tag type %r at offset %d' % (t, self.pos))

    def root(self):
        t = self.num('b')
        self.string()
        return self.payload(t)


def load(raw):
    if raw[:2] == b'\x1f\x8b':
        raw = gzip.decompress(raw)
    return Reader(raw).root()

# ---------------------------------------------------------------- SNBT writer

def _q(s):
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _key(k):
    return k if k and all(c.isalnum() or c in '_-.+' for c in k) else _q(k)


def snbt(t, v, ind=0):
    """Pretty, deterministic SNBT (compound keys sorted)."""
    pad, pad1 = '  ' * ind, '  ' * (ind + 1)
    if t == 1: return '%db' % v
    if t == 2: return '%ds' % v
    if t == 3: return '%d' % v
    if t == 4: return '%dL' % v
    if t == 5: return '%rf' % v
    if t == 6: return '%rd' % v
    if t == 8: return _q(v)
    if t in (7, 11, 12):
        pre = {7: 'B;', 11: 'I;', 12: 'L;'}[t]
        return '[' + pre + ','.join(map(str, v)) + ']'
    if t == 10:
        if not v:
            return '{}'
        items = [pad1 + _key(k) + ': ' + snbt(x.type, x.value, ind + 1)
                 for k, x in sorted(v.items())]
        return '{\n' + ',\n'.join(items) + '\n' + pad + '}'
    if t == 9:
        et, items = v
        if not items:
            return '[]'
        parts = [snbt(et, x, ind + 1) for x in items]
        if et in (9, 10) or sum(map(len, parts)) > 80:
            return '[\n' + ',\n'.join(pad1 + p for p in parts) + '\n' + pad + ']'
        return '[' + ', '.join(parts) + ']'
    raise ValueError(t)

# ---------------------------------------------------------------- blueprint

def g(c, key, default=None):
    tag = c.get(key)
    return tag.value if tag is not None else default


def state_name(entry):
    name = g(entry, 'Name', '?')
    props = g(entry, 'Properties')
    if props:
        name += '[' + ','.join('%s=%s' % (k, props[k].value) for k in sorted(props)) + ']'
    return name


def unpack_blocks(ints, count):
    shorts = []
    for i in ints:
        shorts.append((i >> 16) & 0xFFFF)
        shorts.append(i & 0xFFFF)
    return shorts[:count]


def convert(raw, out):
    root = load(raw)
    w = out.write

    sx, sy, sz = g(root, 'size_x', 0), g(root, 'size_y', 0), g(root, 'size_z', 0)
    w('# Structurize blueprint\n')
    w('name: %s\n' % g(root, 'name', ''))
    w('version: %s\n' % g(root, 'version', ''))
    w('mcversion: %s\n' % g(root, 'mcversion', ''))
    w('size: x=%d y=%d z=%d\n' % (sx, sy, sz))
    mods = g(root, 'required_mods', (8, []))[1]
    w('required_mods: %s\n' % ', '.join(sorted(mods)))
    arch = g(root, 'architects')
    if arch:
        w('architects: %s\n' % ', '.join(arch[1]))

    # Any top-level tags we don't specifically handle, so nothing is hidden.
    handled = {'size_x', 'size_y', 'size_z', 'name', 'version', 'mcversion',
               'required_mods', 'architects', 'palette', 'blocks',
               'tile_entities', 'entities'}
    for k in sorted(set(root) - handled):
        t = root[k]
        w('%s: %s\n' % (k, snbt(t.type, t.value)))

    palette = [state_name(e) for e in g(root, 'palette', (10, []))[1]]
    w('\n# palette (%d entries, sorted)\n' % len(palette))
    for name in sorted(set(palette)):
        w('  %s\n' % name)

    # Block list, one line per non-air block, grouped by layer.
    total = sx * sy * sz
    idx = unpack_blocks(g(root, 'blocks', []), total)
    counts = {}
    layers = []
    i = 0
    for y in range(sy):
        rows = []
        for z in range(sz):
            for x in range(sx):
                p = idx[i] if i < len(idx) else 0
                i += 1
                name = palette[p] if p < len(palette) else '<bad palette index %d>' % p
                counts[name] = counts.get(name, 0) + 1
                if name != 'minecraft:air':
                    rows.append('%3d %3d %3d  %s\n' % (x, y, z, name))
        layers.append((y, rows))

    w('\n# block counts\n')
    for name in sorted(counts):
        w('  %6d  %s\n' % (counts[name], name))

    w('\n# blocks: x y z  state  (air omitted)\n')
    for y, rows in layers:
        w('\n## layer y=%d (%d blocks)\n' % (y, len(rows)))
        w(''.join(rows))

    def pos_key(c):
        return (g(c, 'y', 0), g(c, 'z', 0), g(c, 'x', 0), g(c, 'id', ''))

    tes = sorted(g(root, 'tile_entities', (10, []))[1], key=pos_key)
    w('\n# tile entities (%d)\n' % len(tes))
    for te in tes:
        x, y, z = g(te, 'x', '?'), g(te, 'y', '?'), g(te, 'z', '?')
        w('\n## tile entity %s at %s %s %s\n' % (g(te, 'id', '?'), x, y, z))
        w(snbt(10, te) + '\n')

    ents = g(root, 'entities', (10, []))[1]
    w('\n# entities (%d)\n' % len(ents))
    for e in ents:
        w('\n## entity %s\n' % g(e, 'id', '?'))
        w(snbt(10, e) + '\n')


def main():
    if len(sys.argv) != 2:
        sys.exit('usage: blueprint2txt.py FILE.blueprint')
    with open(sys.argv[1], 'rb') as f:
        raw = f.read()
    out = io.StringIO()
    try:
        convert(raw, out)
    except Exception as exc:  # never break `git diff`; fall back to a notice
        sys.stdout.write('# could not parse blueprint: %s\n' % exc)
        return
    sys.stdout.reconfigure(encoding='utf-8', newline='\n')
    sys.stdout.write(out.getvalue())


if __name__ == '__main__':
    main()
