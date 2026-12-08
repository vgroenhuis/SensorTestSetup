"""Small KiCad schematic writer: parts are placed in titled blocks and connected by net name.

Every pin gets a short wire with a net label (or a power symbol); nets used on more than one
sheet become global labels. The block layout is automatic. Output: KiCad 10 files; `v7=True`
writes the same content in the KiCad 7 format (only used to run ERC with an older kicad-cli).
"""
import math
import os
import re
import uuid

NS = uuid.UUID('7d6f2201-bb16-433b-a012-f387f0c014ff')      # uuid of the root sheet
POWER_SYMBOLS = {'GND': 'power:GND', '+3V3': 'power:+3V3', '+5V': 'power:+5V'}
SUPPLY = {'+3V3', '+5V'}    # positive supply nets (a design adds its own): drawn at the top of a two-pin part
NC = 'NC'
DEBUG = bool(os.environ.get('SCHGEN_DEBUG'))
STUB = 2.54
CHAR = 1.0          # estimated label width per character, mm


class Sym(str):
    """A bare (unquoted) s-expression token."""


def parse(text):
    stack = [[]]
    for m in re.finditer(r'\(|\)|"(?:\\.|[^"\\])*"|[^\s()"]+', text):
        s = m.group(0)
        if s == '(':
            stack.append([])
        elif s == ')':
            done = stack.pop()
            stack[-1].append(done)
        elif s[0] == '"':
            stack[-1].append(s[1:-1].replace('\\"', '"').replace('\\n', '\n').replace('\\\\', '\\'))
        else:
            stack[-1].append(Sym(s))
    return stack[0][0]


def num(v):
    if isinstance(v, int):
        return str(v)
    s = ('%.4f' % v).rstrip('0').rstrip('.')
    return '0' if s in ('-0', '') else s


def atom(x):
    if isinstance(x, Sym):
        return str(x)
    if isinstance(x, str):
        return '"' + x.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n') + '"'
    return num(x)


def flat(x):
    return '(' + ' '.join(flat(e) for e in x) + ')' if isinstance(x, list) else atom(x)


def dump(x, ind=0):
    if not isinstance(x, list):
        return atom(x)
    if all(not isinstance(e, list) for e in x) or x[0] in ('pts', 'font', 'stroke', 'fill') and len(flat(x)) < 110:
        return flat(x)
    out = '(' + atom(x[0])
    for e in x[1:]:
        out += ('\n' + '\t' * (ind + 1) + dump(e, ind + 1)) if isinstance(e, list) else ' ' + atom(e)
    return out + '\n' + '\t' * ind + ')'


def find(x, name):
    return [e for e in x if isinstance(e, list) and e and e[0] == name]


def first(x, name):
    f = find(x, name)
    return f[0] if f else None


def S(name, *items):
    return [Sym(name), *items]


def yes(b):
    return Sym('yes' if b else 'no')


def uid(*key):
    return str(uuid.uuid5(NS, '/'.join(str(k) for k in key)))


def snap(v, grid=1.27):
    return round(round(v / grid) * grid, 4)


def font(size=1.27):
    return S('font', S('size', size, size))


# ---------------------------------------------------------------------------------------------
# Symbol libraries
# ---------------------------------------------------------------------------------------------

class Library:
    def __init__(self, kicad_symbols, espressif_sym, project_lib='OfficeDeskSetup'):
        self.dir = kicad_symbols
        self.esp_path = espressif_sym
        self.project_lib = project_lib
        self.custom = {}
        self.cache = {}
        self.esp = None

    def raw(self, lib, name):
        if lib == self.project_lib:
            if name not in self.custom:         # copied from the Espressif library into the project library
                self.custom[name] = self.raw('PCM_Espressif', name)
            return self.custom[name]
        if lib == 'PCM_Espressif':
            if self.esp is None:
                self.esp = parse(open(self.esp_path).read())
            sym = next(s for s in find(self.esp, 'symbol') if s[1] == name)
        else:
            path = os.path.join(self.dir, lib + '.kicad_symdir', name + '.kicad_sym')
            if os.path.exists(path):
                sym = first(parse(open(path).read()), 'symbol')
            else:
                whole = parse(open(os.path.join(self.dir, lib + '.kicad_sym')).read())
                sym = next(s for s in find(whole, 'symbol') if s[1] == name)
        ext = first(sym, 'extends')
        if not ext:
            return sym
        parent = self.raw(lib, ext[1])          # flatten a derived symbol: the parent's body, own properties
        props = {p[1]: p for p in find(sym, 'property')}
        out = [Sym('symbol'), name]
        for e in parent[2:]:
            if isinstance(e, list) and e[0] == 'property':
                out.append(props.pop(e[1], e))
            elif isinstance(e, list) and e[0] == 'symbol':
                out.append([e[0], name + e[1][len(parent[1]):], *e[2:]])
            else:
                out.append(e)
        at = next(i for i, e in enumerate(out) if isinstance(e, list) and e[0] == 'symbol')
        out[at:at] = list(props.values())
        return out

    def get(self, lib_id):
        if lib_id not in self.cache:
            lib, name = lib_id.split(':')
            self.cache[lib_id] = LibSymbol(lib_id, self.raw(lib, name))
        return self.cache[lib_id]

    def box(self, name, left, right, ref='U', footprint='', datasheet='', description=''):
        """A rectangular symbol; left/right: lists of (number, name, type) or None for a gap."""
        rows = max(len(left), len(right))
        width = snap(max(12.7, 6 + 1.1 * max(len(l[1]) if l else 0 for l in left)
                         + 1.1 * max([len(r[1]) if r else 0 for r in right] or [0])), 5.08)
        top = snap((rows - 1) * 2.54 / 2, 2.54)
        half = width / 2

        def prop(key, value, x, y, hide=False, just=None):
            p = S('property', key, value, S('at', x, y, 0), S('show_name', yes(False)), S('do_not_autoplace', yes(False)))
            if hide:
                p.append(S('hide', yes(True)))
            eff = S('effects', font())
            if just:
                eff.append(S('justify', Sym(just)))
            p.append(eff)
            return p

        pins = []
        for side, lst in ((-1, left), (1, right)):
            for i, p in enumerate(lst):
                if p:
                    pins.append(S('pin', Sym(p[2]), Sym('line'), S('at', side * (half + 2.54), top - i * 2.54, 0 if side < 0 else 180),
                                  S('length', 2.54), S('name', p[1], S('effects', font())), S('number', str(p[0]), S('effects', font()))))
        sym = S('symbol', name, S('pin_names', S('offset', 1.016)), S('exclude_from_sim', yes(False)), S('in_bom', yes(True)),
                S('on_board', yes(True)), S('in_pos_files', yes(True)), S('duplicate_pin_numbers_are_jumpers', yes(False)),
                prop('Reference', ref, -half, top + 5.08, just='left'), prop('Value', name, -half, top + 3.3, just='left'),
                prop('Footprint', footprint, 0, 0, hide=True), prop('Datasheet', datasheet, 0, 0, hide=True),
                prop('Description', description, 0, 0, hide=True),
                S('symbol', name + '_0_1', S('rectangle', S('start', -half, top + 2.54), S('end', half, top - rows * 2.54),
                                              S('stroke', S('width', 0.254), S('type', Sym('default'))), S('fill', S('type', Sym('background'))))),
                S('symbol', name + '_1_1', *pins), S('embedded_fonts', yes(False)))
        self.custom[name] = sym
        return self.project_lib + ':' + name

    def write_project_lib(self, path):
        tree = S('kicad_symbol_lib', S('version', 20251024), S('generator', 'schgen'), S('generator_version', '10.0'),
                 *[self.custom[k] for k in sorted(self.custom)])
        open(path, 'w').write(dump(tree) + '\n')


class LibSymbol:
    def __init__(self, lib_id, tree):
        self.lib_id = lib_id
        self.tree = [tree[0], lib_id, *tree[2:]]
        self.props = {p[1]: p for p in find(tree, 'property')}
        self.pins = []
        xs, ys = [], []
        for unit in find(tree, 'symbol'):
            u, style = (int(v) for v in unit[1].rsplit('_', 2)[1:])
            if style > 1:
                continue
            for p in find(unit, 'pin'):
                at = first(p, 'at')
                hide = first(p, 'hide')
                self.pins.append(dict(unit=u, type=str(p[1]), name=first(p, 'name')[1], num=first(p, 'number')[1],
                                      x=float(at[1]), y=float(at[2]), a=int(float(at[3])), len=float(first(p, 'length')[1]),
                                      hide=bool(hide and hide[1] == 'yes')))
            for g in unit[2:]:
                if isinstance(g, list) and g[0] != 'pin':
                    for pt in self._points(g):
                        xs.append(pt[0])
                        ys.append(pt[1])
        self.units = max([p['unit'] for p in self.pins] or [1])
        self.gx = (min(xs or [0]), max(xs or [0]))
        self.gy = (min(ys or [0]), max(ys or [0]))

    def _points(self, g):
        out = []
        for e in g[1:]:
            if isinstance(e, list):
                if e[0] in ('start', 'end', 'mid', 'xy', 'center', 'at'):
                    out.append((float(e[1]), float(e[2])))
                elif e[0] == 'pts':
                    out += self._points(e)
        return out


def rotate(x, y, rot):
    """Library coordinates (y up) to schematic offsets (y down) for a symbol rotation."""
    return {0: (x, -y), 90: (-y, -x), 180: (-x, y), 270: (y, x)}[rot]


# ---------------------------------------------------------------------------------------------
# Design, sheets and blocks
# ---------------------------------------------------------------------------------------------

class Design:
    def __init__(self, library, project, title, rev, date, company=''):
        self.lib = library
        self.project = project
        self.meta = dict(title=title, rev=rev, date=date, company=company)
        self.global_nets = set()
        self.pin_count = {}
        self.reset()

    def reset(self):
        self.sheets = []
        self.refs = {}
        self.netlist = {}           # ref -> {pin number: net}
        self.net_sheets = {}        # net -> set of sheet names
        self.parts = []

    def sheet(self, name, title, paper='A3'):
        sh = Sheet(self, name, title, paper, len(self.sheets) + 2)
        self.sheets.append(sh)
        return sh

    def ref(self, prefix):
        self.refs[prefix] = self.refs.get(prefix, 0) + 1
        return prefix + str(self.refs[prefix])

    def settle_globals(self):
        self.global_nets = {n for n, s in self.net_sheets.items() if len(s) > 1 and n not in POWER_SYMBOLS}
        self.pin_count = {}         # net -> number of pins (known after the first pass)
        for pins in self.netlist.values():
            for net in pins.values():
                if net:
                    self.pin_count[net] = self.pin_count.get(net, 0) + 1


PAPER = {'A4': (297, 210), 'A3': (420, 297), 'A2': (594, 420), 'A1': (841, 594)}


class Sheet:
    def __init__(self, design, name, title, paper, page):
        self.d = design
        self.name = name
        self.title = title
        self.paper = paper
        self.page = page
        self.uuid = uid('sheet', name)
        self.path = '/%s/%s' % (NS, self.uuid)
        self.blocks = []
        self.items = []
        self.used = {}
        self.count = 0

    def block(self, title):
        b = Block(self, title)
        self.blocks.append(b)
        return b

    def uid(self, kind):
        self.count += 1
        return uid(self.name, kind, self.count)

    # -- primitives ---------------------------------------------------------------------------
    def wire(self, a, b):
        self.items.append(S('wire', S('pts', S('xy', a[0], a[1]), S('xy', b[0], b[1])),
                            S('stroke', S('width', 0), S('type', Sym('default'))), S('uuid', self.uid('wire'))))

    def text(self, s, x, y, size=1.27, bold=False):
        f = font(size)
        if bold:
            f.append(S('bold', yes(True)))
        self.items.append(S('text', s, S('exclude_from_sim', yes(False)), S('at', x, y, 0),
                            S('effects', f, S('justify', Sym('left'), Sym('top'))), S('uuid', self.uid('text'))))

    def rect(self, x0, y0, x1, y1):
        self.items.append(S('rectangle', S('start', x0, y0), S('end', x1, y1), S('stroke', S('width', 0.15), S('type', Sym('dash'))),
                            S('fill', S('type', Sym('none'))), S('uuid', self.uid('rect'))))

    def junction(self, x, y):
        self.items.append(S('junction', S('at', x, y), S('diameter', 0), S('color', 0, 0, 0, 0), S('uuid', self.uid('junction'))))

    def label(self, net, x, y, d):
        angle = {(1, 0): 0, (-1, 0): 180, (0, -1): 90, (0, 1): 270}[d]
        just = S('justify', Sym('right' if angle in (180, 270) else 'left'))
        if net in self.d.global_nets:
            self.items.append(S('global_label', net, S('shape', Sym('passive')), S('at', x, y, angle), S('fields_autoplaced', yes(True)),
                                S('effects', font(1.0), just), S('uuid', self.uid('glabel')),
                                S('property', 'Intersheetrefs', '${INTERSHEET_REFS}', S('at', x, y, 0), S('hide', yes(True)),
                                  S('show_name', yes(False)), S('do_not_autoplace', yes(False)), S('effects', font()))))
        else:
            just.append(Sym('bottom'))
            self.items.append(S('label', net, S('at', x, y, angle), S('effects', font(), just), S('uuid', self.uid('label'))))

    def label_len(self, net):
        return len(net) * CHAR * (0.85 if net in self.d.global_nets else 1) + (4 if net in self.d.global_nets else 1)

    def attach(self, pt, d, net, stub=STUB):
        """Connect a pin end to a net; returns how far the drawing reaches beyond the pin."""
        self.d.net_sheets.setdefault(net, set()).add(self.name)
        if net == NC:
            self.items.append(S('no_connect', S('at', pt[0], pt[1]), S('uuid', self.uid('nc'))))
            return 1.5
        end = (pt[0] + d[0] * stub, pt[1] + d[1] * stub)
        self.wire(pt, end)
        if net in POWER_SYMBOLS:
            up = net != 'GND'
            rot = {(0, 1): 0, (1, 0): 90, (0, -1): 180, (-1, 0): 270}[d]
            if up:
                rot = (rot + 180) % 360
            self.place(POWER_SYMBOLS[net], '#PWR', net, end[0], end[1], rot=rot, power_dir=d)
            return STUB + 4 + (len(net) * CHAR if d[0] else 2.5)
        self.label(net, end[0], end[1], d)
        return stub + self.label_len(net)

    def place(self, lib_id, prefix, value, x, y, rot=0, unit=1, ref=None, fields=None, dnp=False, power_dir=None,
              text=None, in_bom=True):
        """Write one symbol instance; returns (ref, library symbol)."""
        sym = self.d.lib.get(lib_id)
        self.used[lib_id] = sym
        ref = ref or self.d.ref(prefix)
        fields = dict(fields or {})
        power = prefix == '#PWR'

        def prop(key, val, px, py, angle=0, hide=False, just=None):
            p = S('property', key, val, S('at', snap(px, 0.01), snap(py, 0.01), angle))
            if hide:
                p.append(S('hide', yes(True)))
            p += [S('show_name', yes(False)), S('do_not_autoplace', yes(False))]
            eff = S('effects', font())
            if just:
                eff.append(S('justify', Sym(just)))
            p.append(eff)
            return p

        def lib_at(key):
            at = first(sym.props[key], 'at')
            dx, dy = rotate(float(at[1]), float(at[2]), rot)
            return x + dx, y + dy

        def lib_just(key):
            j = first(first(sym.props[key], 'effects'), 'justify')
            return ' '.join(j[1:]) if j else None

        props = []
        if power:
            d = power_dir
            reach = 3.2 + (len(value) * CHAR / 2 if d[0] else 0.6)
            props.append(prop('Reference', ref, x, y, hide=True))
            props.append(prop('Value', value, x + d[0] * reach, y + d[1] * reach, 90 if rot in (90, 270) else 0,
                              hide=(value == 'GND' and d != (0, 1))))
        elif text:      # explicit (dx, dy, angle, justify) for reference and value
            props.append(prop('Reference', ref, x + text[0][0], y + text[0][1], text[0][2], just=text[0][3]))
            props.append(prop('Value', value, x + text[1][0], y + text[1][1], text[1][2], just=text[1][3]))
        else:
            props.append(prop('Reference', ref, *lib_at('Reference'), just=lib_just('Reference')))
            props.append(prop('Value', value, *lib_at('Value'), just=lib_just('Value')))
        for key in ('Footprint', 'Datasheet', 'Description'):
            val = fields.pop(key, sym.props[key][2] if key in sym.props else '')
            props.append(prop(key, val, x, y, hide=True))
        for key, val in fields.items():
            props.append(prop(key, val, x, y, hide=True))
        pins = [S('pin', p['num'], S('uuid', uid(self.name, ref, unit, p['num'], i)))
                for i, p in enumerate(sym.pins) if p['unit'] in (0, unit)]
        self.items.append(S('symbol', S('lib_id', lib_id), S('at', x, y, rot), S('unit', unit), S('body_style', 1),
                            S('exclude_from_sim', yes(False)), S('in_bom', yes(in_bom and not prefix.startswith('#'))), S('on_board', yes(True)),
                            S('in_pos_files', yes(True)), S('dnp', yes(dnp)), S('uuid', uid(self.name, 'sym', ref, unit)),
                            *props, *pins,
                            S('instances', S('project', self.d.project, S('path', self.path, S('reference', ref), S('unit', unit))))))
        if not prefix.startswith('#'):
            self.d.parts.append(dict(ref=ref, value=value, lib_id=lib_id, sheet=self.name, unit=unit, dnp=dnp,
                                     footprint=props[2][2], fields=fields, block=getattr(self, 'block', '')))
        return ref, sym

    def part(self, lib_id, prefix, value, x, y, nets, rot=0, unit=1, ref=None, hook=None, **kw):
        """Place a symbol and connect its pins. nets: {pin number or name: net}, or a list in pin-number order.
        Returns (ref, extents) with extents = how far the drawing reaches left, right, up, down of (x, y).
        hook(pin end, direction, net): called for each connected pin; if it returns a reach (mm beyond the pin) the
        caller wires the pin (see Bus), if None the pin gets its stub and label here."""
        sym = self.d.lib.get(lib_id)
        mine = [p for p in sym.pins if p['unit'] in (0, unit)]
        if isinstance(nets, (list, tuple)):
            nets = {str(i + 1): n for i, n in enumerate(nets)}
        nets = dict(nets)
        ref, _ = self.place(lib_id, prefix, value, x, y, rot=rot, unit=unit, ref=ref, **kw)
        ext = [-sym.gx[0], sym.gx[1], sym.gy[1], -sym.gy[0]] if rot == 0 else [3.0, 3.0, 3.0, 3.0]
        if rot == 0 and not kw.get('text'):
            for key, s in (('Reference', ref), ('Value', value)):       # room for the reference and value texts
                at = first(sym.props[key], 'at')
                just = first(first(sym.props[key], 'effects'), 'justify')
                just = just[1] if just and just[1] in ('left', 'right') else 'centre'
                w = len(s) * CHAR + 1
                tx = float(at[1])
                lo, hi = {'left': (tx, tx + w), 'right': (tx - w, tx), 'centre': (tx - w / 2, tx + w / 2)}[just]
                ext[0], ext[1] = max(ext[0], -lo), max(ext[1], hi)
                ext[2], ext[3] = max(ext[2], float(at[2]) + 1), max(ext[3], -float(at[2]) + 1)
        table = self.d.netlist.setdefault(ref, {})
        visible = {}
        for p in mine:
            if p['hide']:
                continue
            key = p['num'] if p['num'] in nets else p['name']
            if key not in nets:
                if p['type'] == 'no_connect':
                    nets[key] = NC
                else:
                    raise KeyError('%s %s: pin %s (%s) has no net' % (ref, value, p['num'], p['name']))
            if key == p['name'] and p['type'] != 'no_connect' and sum(1 for o in mine if o['name'] == key and not o['hide']) > 1:
                raise KeyError('%s %s: pin name %s is not unique, use numbers' % (ref, value, key))
            net = nets[key]
            nets.setdefault('_used', set()).add(key)
            dx, dy = rotate(p['x'], p['y'], rot)
            ax, ay = rotate(math.cos(math.radians(p['a'])), math.sin(math.radians(p['a'])), rot)
            d = (-round(ax), -round(ay))
            stub = STUB
            if d[0] and net != NC and net not in POWER_SYMBOLS and net not in self.d.global_nets:
                # a global label on the pin just above would cover this label's text: start beyond it
                for o in mine:
                    ox, oy = rotate(o['x'], o['y'], rot)
                    if o is not p and not o['hide'] and abs(ox - dx) < 0.01 and abs(oy - (dy - 2.54)) < 0.01:
                        other = nets.get(o['num'], nets.get(o['name']))
                        if other in self.d.global_nets:
                            stub = snap(STUB + self.label_len(other) + 1.27, 2.54)
            self.stub = stub        # (for the hook: where this pin's label starts)
            reach = hook((snap(x + dx, 0.01), snap(y + dy, 0.01)), d, net) if hook and net != NC else None
            if reach is None:
                reach = self.attach((snap(x + dx, 0.01), snap(y + dy, 0.01)), d, net, stub)
            else:
                self.d.net_sheets.setdefault(net, set()).add(self.name)
            table[p['num']] = None if net == NC else net
            visible[(p['x'], p['y'])] = table[p['num']]
            i = 0 if d[0] < 0 else 1 if d[0] > 0 else 2 if d[1] < 0 else 3
            ext[i] = max(ext[i], abs(dx if d[0] else dy) + reach)
            for j, off in ((0, -dx), (1, dx), (2, -dy), (3, dy)):       # room for the label's height
                ext[j] = max(ext[j], off + (1.5 if j < 2 else 2.0))
        for p in mine:
            if p['hide']:
                if p['type'] == 'power_in' and (p['x'], p['y']) not in visible:
                    raise ValueError('%s: hidden power pin %s' % (ref, p['name']))
                table[p['num']] = visible.get((p['x'], p['y']))
        unknown = set(nets) - nets.get('_used', set()) - {'_used'}
        if unknown:
            raise KeyError('%s %s: no such pins %s' % (ref, value, sorted(unknown)))
        return ref, ext

    # -- output -------------------------------------------------------------------------------
    def layout(self, tallest_first=False, corners=False):
        """Pack the blocks onto the sheet. Shelves: in the given order, or the tallest first (which wastes less of
        each shelf). Corners: each block, the tallest first, at the highest free place beside or below the blocks
        already there, which also fills the room under a low block. The references follow the given order anyway."""
        w, h = PAPER[self.paper]
        order = sorted(self.blocks, key=lambda b: -b.size()[1]) if tallest_first or corners else self.blocks

        def inside(x, y, bw, bh):       # inside the frame, and clear of the title block in the lower right corner
            return not (y + bh > h - 12 or x + bw > w - 8 or (y + bh > h - 50 and x + bw > w - 195))

        if corners:
            placed = []
            for b in order:
                bw, bh = b.size()
                spots = [(12.7, 15.24)] + [(px + pw + 5.08, py) for px, py, pw, ph in placed]                     + [(px, py + ph + 5.08) for px, py, pw, ph in placed]
                free = [(snap(y, 2.54), snap(x, 2.54)) for x, y in spots
                        if inside(snap(x, 2.54), snap(y, 2.54), bw, bh)
                        and not any(snap(x, 2.54) < px + pw + 2.5 and px < snap(x, 2.54) + bw + 2.5
                                    and snap(y, 2.54) < py + ph + 2.5 and py < snap(y, 2.54) + bh + 2.5
                                    for px, py, pw, ph in placed)]
                if not free:
                    raise ValueError('sheet %s: block "%s" does not fit on %s' % (self.name, b.title, self.paper))
                y, x = min(free)
                b.origin = (x, y)
                placed.append((x, y, bw, bh))
            return
        x, y, shelf = 12.7, 15.24, 0
        for b in order:
            bw, bh = b.size()
            if x + bw > w - 10 and x > 12.7:
                x, y, shelf = 12.7, y + shelf + 5.08, 0
            b.origin = (snap(x, 2.54), snap(y, 2.54))
            x += bw + 5.08
            shelf = max(shelf, bh)
            if DEBUG:
                print('   %-9s %-4s %4.0f x %4.0f  %s' % (self.name, self.paper, bw, bh, b.title))
            if not inside(x - 5.08 - bw, y, bw, bh):
                raise ValueError('sheet %s: block "%s" does not fit on %s (x %.0f, y %.0f)' % (self.name, b.title, self.paper, x, y + bh))

    def render(self):
        self.items, self.used, self.count = [], {}, 0
        ways = [(paper, *mode) for paper in ('A3', 'A2', 'A1') for mode in ((False, False), (True, False), (False, True))]
        for paper, tallest_first, corners in ways:
            self.paper = paper
            try:
                self.layout(tallest_first, corners)
                break
            except ValueError:
                if (paper, tallest_first, corners) == ways[-1]:
                    raise
        for b in self.blocks:
            b.render()

    def tree(self):
        m = self.d.meta
        return S('kicad_sch', S('version', 20260306), S('generator', 'eeschema'), S('generator_version', '10.0'),
                 S('uuid', self.uuid), S('paper', self.paper),
                 S('title_block', S('title', '%s: %s' % (m['title'], self.title)), S('date', m['date']), S('rev', m['rev']),
                   S('company', m['company'])),
                 S('lib_symbols', *[self.used[k].tree for k in sorted(self.used)]),
                 *self.items, S('embedded_fonts', yes(False)))


class Block:
    """A titled frame; items stack downwards in columns."""

    def __init__(self, sheet, title):
        self.sh = sheet
        self.title = title
        self.cols = [[]]
        self.origin = (0, 0)
        self._size = None

    def col(self):
        self.cols.append([])
        return self

    def _add(self, item):
        self.cols[-1].append(item)
        self._size = None
        return item

    def _run(self, kind, **kw):
        """The current row table / strip, if the last item is one of that kind."""
        last = self.cols[-1][-1] if self.cols[-1] else None
        if isinstance(last, kind) and all(getattr(last, k) == v for k, v in kw.items()):
            return last
        return self._add(kind(self, **kw))

    # -- items --------------------------------------------------------------------------------
    def ic(self, lib_id, prefix, value, nets, flow=False, **kw):
        if flow:
            self._run(Flow).parts.append((lib_id, prefix, value, nets, kw))
        else:
            self._add(Ic(self, lib_id, prefix, value, nets, kw))

    def row(self, lib_id, prefix, value, a, b, **kw):
        """A two-pin part drawn horizontally: net a on pin 1, net b on pin 2."""
        self._run(Rows).parts.append((lib_id, prefix, value, a, b, kw))

    def strip(self, lib_id, prefix, value, a, b, **kw):
        """A two-pin part drawn vertically (pin 1 up), side by side with its neighbours."""
        self._run(Strip).parts.append((lib_id, prefix, value, a, b, kw))

    def note(self, text):
        self._add(Note(self, text))

    def gap(self, h=2.54):
        self._add(Gap(self, h))

    def skip_ref(self, prefix):
        """Leave the next reference number of this prefix unused (a removed part's)."""
        self._add(RefGap(self, prefix))

    def take(self):
        """Give two-pin parts and test points of this block to the pins of its ICs and transistors (see Ic): they are
        then drawn on the pin's wire instead of in their table. Parts that already stand in a series column of their
        table stay there, and so does a part that finds no room near its pin."""
        sh = self.sh
        tables = [item for col in self.cols for item in col if isinstance(item, (Rows, Strip))]
        flows = [item for col in self.cols for item in col if isinstance(item, Flow)]
        settled = set()
        for table in tables:
            parts = table.todo
            if isinstance(table, Rows):
                how = orient(parts)
                stand = [q for q, f in zip(parts, how) if f is not None]
                cols = stacks(stand, [bool(f) for f in how if f is not None])
            else:
                cols = stacks(parts)
            parents = {parent for _, _, parent in cols}
            for i, (col, _, parent) in enumerate(cols):
                if len(col) > 1 or parent is not None or i in parents:
                    settled |= {id(q) for q, _ in col}
        ics = [item for col in self.cols for item in col if isinstance(item, Ic)]
        ics += [q for flow in flows for q in flow.todo if len(q.pins(sh)) > 1]
        ics.sort(key=lambda q: (q.prefix == 'J', len(q.pins(sh))))     # a part goes to a transistor rather than to an IC,
        # and to a connector last
        banned = set()
        for ic in ics:
            ic.att, ic.joins = {}, {}
            if ic.kw.get('rot'):
                continue
            for _ in range(12):
                before = [(t, list(t.todo)) for t in tables + flows]
                ic.plan(sh, tables, flows, settled | banned)
                if not ic.att:
                    break
                bank = ic.bank(sh)
                if bank:        # series parts on neighbouring pins stay together in their table
                    banned |= bank
                    for t, todo in before:
                        t.todo = todo
                    ic.att, ic.joins = {}, {}
                    continue
                saved = (sh.items, sh.d.refs.copy(), sh.count, list(sh.d.parts), dict(sh.d.netlist),
                         {k: set(v) for k, v in sh.d.net_sheets.items()})
                sh.items = []
                ic.put(0, 0)
                sh.items, sh.d.refs, sh.count, sh.d.parts, sh.d.netlist, sh.d.net_sheets = saved
                if not ic.far:
                    break
                if DEBUG:
                    names = {id(q): (q[-1]['ref'] if isinstance(q, tuple) else q.ref) for t in tables + flows for q in before[(tables + flows).index(t)][1]}
                    print('far', ic.ref, [names.get(i) for i in ic.far])
                banned |= set(ic.far)       # try again without the parts that found no room
                for t, todo in before:
                    t.todo = todo
                ic.att, ic.joins = {}, {}
            else:
                for t, todo in before:
                    t.todo = todo
                ic.att, ic.joins = {}, {}

    # -- layout -------------------------------------------------------------------------------
    def size(self):
        if self._size is None:
            self.sh.d.lib  # (sizes come from a dry render)
            saved = (self.sh.items, self.sh.d.refs.copy(), dict(self.sh.d.netlist), list(self.sh.d.parts), self.sh.count,
                     {k: set(v) for k, v in self.sh.d.net_sheets.items()})
            self.sh.items = []
            self._size = self.render(dry=True)
            self.sh.items, self.sh.d.refs, self.sh.d.netlist, self.sh.d.parts, self.sh.count, self.sh.d.net_sheets = saved
        return self._size

    def render(self, dry=False):
        ox, oy = self.origin
        self.sh.block = self.title          # recorded with each part (for the PCB placement)
        x = ox + 2.54
        top = oy + 7.62
        bottom = top
        # references in the order the parts were given, whatever the drawing order
        first = len(self.sh.d.parts)
        given = []
        for col in self.cols:
            for item in col:
                given += item.fix(self.sh)
        self.take()
        for col in self.cols:
            y = top
            width = 0
            for item in col:
                w, h = item.draw(snap(x, 2.54), snap(y, 2.54))
                y = snap(y, 2.54) + h + 2.54
                width = max(width, w)
            x = snap(x, 2.54) + width + 5.08
            bottom = max(bottom, y)
        order = {}
        for i, ref in enumerate(given):
            order.setdefault(ref, i)
        self.sh.d.parts[first:] = sorted(self.sh.d.parts[first:], key=lambda q: order[q['ref']])
        w = max(x - 2.54 - ox, len(self.title) * 1.9 + 6)
        h = bottom - oy
        if not dry:
            self.sh.rect(ox, oy, ox + w, oy + h)
            self.sh.text(self.title, ox + 1.27, oy + 1.27, size=2.0, bold=True)
        return snap(w, 2.54) + 2.54, snap(h, 2.54) + 2.54


def measure(sh, lib_id, prefix, value, nets, kw):
    """Extents (left, right, up, down) of a part with its labels, from a dry placement at the origin."""
    saved = (sh.items, sh.d.refs.copy(), sh.count, list(sh.d.parts))
    sh.items = []
    _, ext = sh.part(lib_id, prefix, value, 0, 0, nets, **kw)
    sh.items, sh.d.refs, sh.count, sh.d.parts = saved
    left, right, up, down = (snap(e + 1.27, 2.54) for e in ext)
    return left, right, up + 1.27, down


def fixed(sh, part):
    """The part with its reference decided (kw is the last element)."""
    kw = part[-1]
    return (*part[:-1], dict(kw, ref=kw.get('ref') or sh.d.ref(part[1])))


def turn(sym, pin, want):
    """The rotation that puts pin number `pin` of a two-pin symbol on the `want` side ((dx, dy), y down)."""
    p = next(q for q in sym.pins if q['num'] == pin)
    for rot in (0, 180, 90, 270):
        x, y = rotate(p['x'], p['y'], rot)
        if x * want[0] > 0 or y * want[1] > 0:
            return rot
    raise ValueError('pin %s of %s is at the centre' % (pin, sym.lib_id))


def upright_text(rot, value):
    """Reference and value texts of an upright two-pin part: to the right of the body."""
    ta = 90 if rot in (90, 270) else 0
    if ta:      # rotated symbols: centred text
        w = max(len(value), 3) * CHAR / 2
        return ((2.3 + 1.5, -1.3, ta, None), (2.3 + w, 1.3, ta, None))
    just = 'left' if rot == 0 else 'right'      # KiCad mirrors the text of a symbol turned over
    return ((2.3, -1.3, ta, just), (2.3, 1.3, ta, just))


NAME_ALL = True     # every net keeps one label, also when all its pins are drawn on one wire: without a label KiCad
                    # names the net after a pin (Net-(U10-~{Alert})) and the board's net names no longer match


def more(d, net, drawn):
    """Does this net get a label where `drawn` of its pins are wired together?"""
    return NAME_ALL or d.pin_count.get(net, 99) > drawn


def plain(net):
    """A signal net: not unconnected, not GND and not a supply."""
    return net != NC and net != 'GND' and net not in POWER_SYMBOLS and net not in SUPPLY


class Trunk:
    """What is drawn on the wire of one pin: parts standing on it (their other net a supply), hanging from it (GND),
    test points, and at the end one part in line, beyond which the next net has its own trunk (sub) or runs back to
    another pin of the same IC (join)."""

    def __init__(self, net):
        self.net = net
        self.ups, self.downs, self.tps = [], [], []
        self.tail = self.far = self.sub = self.join = None

    def lean(self):
        up, down = bool(self.ups or self.tps), bool(self.downs)
        if self.sub:
            u, d = self.sub.lean()
            up, down = up or u, down or d
        return up, down


class Ic:
    """A part with its pins labelled, and the small parts of its block that belong to a pin drawn on that pin's wire
    (see Block.take and Trunk): a pull-up stands on the wire, a pull-down or a capacitor to GND hangs from it, a test
    point sits on it, a series part lies in line and what follows it is drawn beyond (pin, resistor, LED, GND). The
    net keeps a label only if it has more pins than are drawn here. A part in line whose other net is on another pin
    of the same side is wired back to that pin (a bootstrap capacitor). On a pin at the top or the bottom one part
    stands in line with the pin (a diode from a drain up to the supply). Each part goes as near the IC as it fits
    without touching the labels and parts of the other pins; one that would end up far away stays in its table."""

    REACH = 32          # a part on a pin: at most this many 2.54 mm steps beyond the one before it

    def __init__(self, block, lib_id, prefix, value, nets, kw):
        self.b, self.lib_id, self.prefix, self.value, self.nets, self.kw = block, lib_id, prefix, value, nets, kw
        self.att = {}       # pin number -> Trunk
        self.joins = {}     # pin number -> the pin whose in-line part is wired to it
        self.far = []

    def fix(self, sh):
        self.ref = self.kw.get('ref') or sh.d.ref(self.prefix)
        return [self.ref]

    def pins(self, sh):
        sym = sh.d.lib.get(self.lib_id)
        return [p for p in sym.pins if p['unit'] in (0, self.kw.get('unit', 1)) and not p['hide']]

    def net_of(self, p):
        nets = self.nets if isinstance(self.nets, dict) else {str(i + 1): n for i, n in enumerate(self.nets)}
        return nets.get(p['num'], nets.get(p['name']))

    def tp_net(self, sh):
        """The net of a test point (one pin, at the symbol's origin, the symbol above it), else None."""
        pins = self.pins(sh)
        if len(pins) != 1 or (pins[0]['x'], pins[0]['y'], pins[0]['a']) != (0, 0, 90) or self.kw.get('rot'):
            return None
        return self.net_of(pins[0])

    # -- which parts go on which pin --------------------------------------------------------------
    def plan(self, sh, tables, flows, skip):
        d = sh.d
        pins = self.pins(sh)
        self.att, self.joins = {}, {}
        taken = set()

        def cands(net):
            return [(t, q) for t in tables for q in t.todo
                    if id(q) not in skip and id(q) not in taken and (q[3] == net) != (q[4] == net)]

        def grab(t, q):
            taken.add(id(q))
            t.todo.remove(q)

        def build(p, net, depth):
            tr = Trunk(net)
            ups, downs, ins = [], [], []
            for t, q in cands(net):
                o = q[4] if q[3] == net else q[3]
                if o == 'GND' and len(downs) < 3:
                    downs.append([(t, q)])
                elif o in SUPPLY and len(ups) < 3:
                    ups.append([(t, q)])
                elif plain(o):
                    ins.append((t, q))
            tps = [(f, q) for f in flows for q in f.todo if id(q) not in skip and q.tp_net(sh) == net][:2]
            tail = None
            if len(ins) == 1 and depth < 3:
                t, q = ins[0]
                o = q[4] if q[3] == net else q[3]
                rest = [c for c in cands(o) if c[1] is not q]
                ends = [c[1][4] if c[1][3] == o else c[1][3] for c in rest]
                if len(rest) == 1 and d.pin_count.get(o) == 2 and (ends[0] == 'GND' or ends[0] in SUPPLY):
                    # two parts in series to GND or to a supply: one column (resistor, LED, GND)
                    (downs if ends[0] == 'GND' else ups).append([(t, q), rest[0]])
                else:
                    named = d.pin_count.get(net, 99) > len(ups) + len(downs) + len(tps) + 2
                    if not (named and net in d.global_nets):        # (a global label does not go on a wire)
                        tail = ins[0]
            if not ups and not downs and not tps and not tail:
                return None
            for t, q in [c for st in ups + downs for c in st] + tps + ([tail] if tail else []):
                grab(t, q)
            tr.ups = [[q for _, q in st] for st in ups]
            tr.downs = [[q for _, q in st] for st in downs]
            tr.tps = [q for _, q in tps]
            if tail:
                tr.tail = tail[1]
                tr.far = tail[1][4] if tail[1][3] == net else tail[1][3]
                back = self.back(pins, p, tr.far)
                if back:
                    tr.join = back['num']
                    self.joins[back['num']] = p['num']
                else:
                    tr.sub = build(p, tr.far, depth + 1)
            return tr

        for p in pins:
            net = self.net_of(p)
            if net is None or not plain(net):
                continue
            if p['a'] in (0, 180):
                tr = build(p, net, 0)
                if tr:
                    self.att[p['num']] = tr
            else:       # a pin at the top (bottom): one part to a supply (to GND) in line with it
                up = p['a'] == 270
                for t, q in cands(net):
                    o = q[4] if q[3] == net else q[3]
                    if (o in SUPPLY) if up else (o == 'GND'):
                        tr = Trunk(net)
                        (tr.ups if up else tr.downs).append([q])
                        grab(t, q)
                        self.att[p['num']] = tr
                        break
        for num in self.joins:
            if num not in self.att:
                self.att[num] = Trunk(self.net_of(next(p for p in pins if p['num'] == num)))

    def bank(self, sh):
        """The in-line parts on pins directly below one another: only every second one would fit."""
        rows = {}
        for p in self.pins(sh):
            tr = self.att.get(p['num'])
            if tr and tr.tail and not tr.join and p['a'] in (0, 180):
                rows[(p['x'], round(p['y'] / 2.54))] = tr.tail
        return {id(q) for (x, r), q in rows.items() if (x, r - 1) in rows or (x, r + 1) in rows}

    def back(self, pins, p, net):
        """The nearest other pin on the same side that is on `net`, with no connected pin between the two."""
        if not plain(net):
            return None
        side = [q for q in pins if q['x'] == p['x'] and q['a'] == p['a']]
        best = None
        for q in side:
            if q is p or self.net_of(q) != net or q['num'] in self.joins or self.joins.get(p['num']) == q['num']:
                continue
            lo, hi = sorted((p['y'], q['y']))
            if any(lo < o['y'] < hi and self.net_of(o) != NC for o in side):
                continue
            if best is None or abs(q['y'] - p['y']) < abs(best['y'] - p['y']):
                best = q
        return best

    # -- drawing ----------------------------------------------------------------------------------
    def draw(self, x, y):
        sh = self.b.sh
        saved = (sh.items, sh.d.refs.copy(), sh.count, list(sh.d.parts))
        sh.items = []
        ext = self.put(0, 0)
        sh.items, sh.d.refs, sh.count, sh.d.parts = saved
        left, right, up, down = (snap(e + 1.27, 2.54) for e in ext)
        up += 1.27
        self.put(x + left, y + up)
        if self.far:
            raise ValueError('%s: a part on a pin found no room in the final drawing' % self.ref)
        return left + right, up + down

    def put(self, cx, cy):
        sh = self.b.sh
        d = sh.d
        sym = d.lib.get(self.lib_id)
        at = {(snap(cx + p['x'], 0.01), snap(cy - p['y'], 0.01)): p['num'] for p in reversed(self.pins(sh))} if not self.kw.get('rot') else {}
        where = {num: pt for pt, num in at.items()}
        rects, todo = [], []

        def hook(pt, dr, net):
            if at.get(pt) in self.att:
                todo.append((pt, dr, self.att[at[pt]], at[pt]))
                return STUB
            if dr[0]:       # the room this pin's label or power symbol takes
                reach = sh.stub + (4 + len(net) * CHAR if net in POWER_SYMBOLS else sh.label_len(net))
                rects.append((min(pt[0], pt[0] + dr[0] * reach), pt[1] - 1.3, max(pt[0], pt[0] + dr[0] * reach), pt[1] + 1.3))
            return None

        _, ext = sh.part(self.lib_id, self.prefix, self.value, cx, cy, self.nets, hook=hook, **dict(self.kw, ref=self.ref))
        if at:          # the body, out to the pin ends on both sides
            xs = [x for x, _ in at] + [cx + sym.gx[0], cx + sym.gx[1]]
            rects.append((min(xs), cy - sym.gy[1], max(xs), cy - sym.gy[0]))
        if at and not self.kw.get('text'):
            for key, text in (('Reference', self.ref), ('Value', self.value)):
                pos = first(sym.props[key], 'at')
                just = first(first(sym.props[key], 'effects'), 'justify')
                just = just[1] if just and just[1] in ('left', 'right') else 'centre'
                w = len(text) * CHAR + 1
                tx, ty = cx + float(pos[1]), cy - float(pos[2])
                lo, hi = {'left': (tx, tx + w), 'right': (tx - w, tx), 'centre': (tx - w / 2, tx + w / 2)}[just]
                rects.append((lo, ty - 1.2, hi, ty + 1.2))
        lost = set(self.att) - {t[3] for t in todo}
        if lost:
            raise ValueError('%s: no pin end found for pins %s' % (self.ref, sorted(lost)))
        mine = []
        self.far = []       # parts that found no place within REACH
        ends = {}           # pin number -> the far end of the part that is wired back to it

        def hit(cand, others):
            return any(c[0] < r[2] and r[0] < c[2] and c[1] < r[3] and r[1] < c[3] for c in cand for r in others)

        def two(q, net):
            lib_id, prefix, value, a, b, kw = q
            psym = d.lib.get(lib_id)
            nets = {psym.pins[0]['num']: a, psym.pins[1]['num']: b}
            near = psym.pins[0]['num'] if a == net else psym.pins[1]['num']
            half = max(max(abs(p['x']), abs(p['y'])) for p in psym.pins[:2])
            tw = max(len(kw['ref']), len(value)) * CHAR + 3.5
            other = b if a == net else a
            olen = 4.5 if other in POWER_SYMBOLS else sh.label_len(other) + 0.5
            return psym, nets, near, half, tw, other, olen

        def stand(st, net, x, y, up):
            """Upright parts in series from (x, y) on a wire: up to their supply or down to GND."""
            at_ = (x, y)
            for q in st:
                lib_id, prefix, value, a, b, kw = q
                psym, nets, near, half, tw, other, olen = two(q, net)
                got = []
                rot = turn(psym, near, (0, 1 if up else -1))
                sh.part(lib_id, prefix, value, x, snap(at_[1] + (-1 if up else 1) * (2.54 + half), 0.01), nets, rot=rot,
                        text=upright_text(rot, value), hook=lambda p2, d2, n2: got.append((p2, d2, n2)) or STUB, **kw)
                for p2, d2, n2 in got:
                    if d2 == (0, 1 if up else -1):
                        sh.wire(at_, p2)
                        if q is not st[0] and NAME_ALL:         # the net between two parts of the column keeps its name
                            sh.label(net, x, snap((at_[1] + p2[1]) / 2, 0.01), (1, 0))
                    elif q is st[-1]:
                        sh.attach(p2, d2, n2)
                    else:
                        nxt = p2
                at_, net = (nxt if q is not st[-1] else at_), other

        def stand_room(st, net, x, y, up):
            reach, wide = STUB, 0
            for q in st:
                psym, nets, near, half, tw, other, olen = two(q, net)
                reach += 2.54 + 2 * half
                wide = max(wide, tw, sh.label_len(net) + 1 if q is not st[0] and NAME_ALL else 0)
                net = other
            reach += olen
            return (x - 2.2, y - reach, x + wide, y - 0.7) if up else (x - 2.2, y + 0.7, x + wide, y + reach)

        def trunk(pt, s, tr, own, segs, num=None):
            """Draw what hangs on the wire from pin end pt in direction s; False if a part found no room."""
            y = pt[1]
            n = len(tr.ups) + len(tr.downs) + len(tr.tps)
            jp = ends.get(num)
            named = more(d, tr.net, 1 + n + bool(tr.tail) + bool(jp))
            xk = lambda k: snap(pt[0] + s * k * 2.54, 0.01)
            k = 0
            tees = []
            on_wire = named and tr.net not in d.global_nets and (tr.tail or n or jp)
            if on_wire:     # the label on the wire, next to the pin
                length = sh.label_len(tr.net)
                ax = pt[0] + s * 1.27
                sh.label(tr.net, ax, y, (s, 0))
                own.append((min(ax, ax + s * length), y - 1.3, max(ax, ax + s * length), y + 0.6))
                k = math.ceil((1.27 + length) / 2.54)
            if jp:          # the part wired back to this pin
                tees.append((jp[0], y))
                sh.wire((jp[0], y), jp)
                k = max(k, round(abs(jp[0] - pt[0]) / 2.54))

            def place(k0, shapes):
                for k1 in range(k0 + 1, k0 + self.REACH + 1):
                    seg = (min(xk(k0), xk(k1)), y - 0.6, max(xk(k0), xk(k1)), y + 0.6)
                    cand = shapes(xk(k1))
                    if not hit([seg], rects) and not hit(cand, rects + own):
                        segs.append(seg)
                        own.extend(cand)
                        return k1
                return None

            for kind, q in [('tp', q) for q in tr.tps] + [('up', q) for q in tr.ups] + [('down', q) for q in tr.downs]:
                if kind == 'tp':
                    w = max(len(q.ref), len(q.value)) * CHAR / 2 + 1
                    k1 = place(k, lambda x: [(x - w, y - 9.5, x + w, y - 0.7)])
                else:
                    k1 = place(k, lambda x: [stand_room(q, tr.net, x, y, kind == 'up')])
                if k1 is None:
                    self.far += [id(q)] if kind == 'tp' else [id(c) for c in q]
                    return False
                k = k1
                tees.append((xk(k), y))
                if kind == 'tp':
                    sh.part(q.lib_id, q.prefix, q.value, xk(k), y, q.nets, hook=lambda *a: 0, **dict(q.kw, ref=q.ref))
                else:
                    stand(q, tr.net, xk(k), y, kind == 'up')
            end = tees[-1] if tees else pt
            ok = True
            if tr.tail:
                q = tr.tail
                lib_id, prefix, value, a, b, kw = q
                psym, nets, near, half, tw, other, olen = two(q, tr.net)
                steps = round(2 * half / 2.54)
                to = where.get(tr.join) if tr.join else None
                below = to and to[1] > y
                total = (len(kw['ref']) + 2 + len(value)) * CHAR * 1.1
                text_w = total if to else max(len(kw['ref']), len(value)) * CHAR

                def shapes(x):
                    far = x + s * 2 * half
                    mid = (x + far) / 2
                    wide = max(half + 0.5, text_w / 2 + 0.5)
                    if to:      # the texts on one line, away from the wire that runs back
                        out = [(mid - wide, y - (1.9 if not below else 4.2), mid + wide, y + (1.9 if below else 4.2)),
                               (far - 0.6, min(y, to[1]) - 0.6, far + 0.6, max(y, to[1]) + 0.6),
                               (min(to[0], far), to[1] - 0.6, max(to[0], far), to[1] + 0.6)]
                    else:
                        out = [(mid - wide, y - 4.2, mid + wide, y + 4.2)]
                        if not tr.sub:
                            out.append((min(far, far + s * (STUB + olen)), y - 1.3, max(far, far + s * (STUB + olen)), y + 1.3))
                    return out
                if to:      # beyond the label on the wire of the pin it runs back to
                    tt = self.att[tr.join]
                    pins_t = 2 + len(tt.ups) + len(tt.downs) + len(tt.tps) + bool(tt.tail)
                    if more(d, tt.net, pins_t) and tt.net not in d.global_nets:
                        k = max(k, math.ceil((1.27 + sh.label_len(tt.net)) / 2.54))
                k1 = place(k, shapes)
                if k1 is None:
                    self.far.append(id(q))
                    return False
                k = k1
                end = (xk(k), y)
                rot = turn(psym, near, (-s, 0))
                ta = 90 if rot in (90, 270) else 0
                if to:
                    ty = -2.5 if below else 2.7
                    text = ((-total / 2 + len(kw['ref']) * CHAR * 0.55, ty, ta, None),
                            (total / 2 - len(value) * CHAR * 0.55, ty, ta, None))
                else:
                    text = ((0, -2.5, ta, None), (0, 2.7, ta, None))
                got = []
                sh.part(lib_id, prefix, value, snap(xk(k) + s * half, 0.01), y, nets, rot=rot, text=text,
                        hook=lambda p2, d2, n2: got.append((p2, d2, n2)) or STUB, **kw)
                for p2, d2, n2 in got:
                    if d2 == (-s, 0):
                        if p2 != end:
                            sh.wire(end, p2)
                    elif to:
                        ends[tr.join] = p2
                    elif tr.sub:
                        ok = trunk(p2, s, tr.sub, own, segs)
                    else:
                        sh.attach(p2, d2, n2)
            elif named and not on_wire:     # (a global label: at the end of the wire)
                length = STUB + sh.label_len(tr.net)
                k1 = next((k1 for k1 in range(k, k + self.REACH)
                           if not hit([(min(xk(k1), xk(k1) + s * length), y - 1.3, max(xk(k1), xk(k1) + s * length), y + 1.3)],
                                      rects + own)
                           and not hit([(min(xk(k), xk(k1)), y - 0.6, max(xk(k), xk(k1)), y + 0.6)], rects)), k)
                segs.append((min(xk(k), xk(k1)), y - 0.6, max(xk(k), xk(k1)), y + 0.6))
                own.append((min(xk(k1), xk(k1) + s * length), y - 1.3, max(xk(k1), xk(k1) + s * length), y + 1.3))
                sh.attach((xk(k1), y), (s, 0), tr.net)
                end = (xk(k1), y)       # (attach draws the stub to the label)
            pts = [pt] + sorted(set(tees), key=lambda t: abs(t[0] - pt[0]))
            if end not in pts:
                pts.append(end)
            for p1, p2 in zip(pts, pts[1:]):
                if p1 != p2:
                    sh.wire(p1, p2)
            for t in set(tees):
                if t != pts[-1]:
                    sh.junction(*t)
            return ok

        def order(t):       # in-line first, then hanging parts from the bottom up, then standing ones from the top down;
            up, down = t[2].lean()      # a pin that another pin's part runs back to after that pin
            y = t[0][1]
            return (t[3] in self.joins, (1, -y) if down and not up else (2, y) if up and not down else (0, y))
        for pt, dr, tr, num in sorted(todo, key=order):
            own, segs = [], []
            if dr[0]:
                trunk(pt, dr[0], tr, own, segs, num)
            else:           # a pin at the top or the bottom: its part in line with it
                up = dr[1] < 0
                q = (tr.ups or tr.downs)[0]
                room = stand_room(q, tr.net, pt[0], pt[1] + (0.7 if up else -0.7), up)
                named = more(d, tr.net, 2)
                if named:
                    ly = snap(pt[1] + dr[1] * 1.27, 0.01)
                    room = (room[0], room[1], max(room[2], pt[0] + sh.label_len(tr.net) + 1), room[3])
                if hit([room], rects):
                    self.far += [id(c) for c in q]
                    continue
                own.append(room)
                stand(q, tr.net, pt[0], pt[1], up)
                if named:
                    sh.label(tr.net, pt[0], ly, (1, 0))
            rects += own + segs
            mine += own + segs
        for x0, y0, x1, y1 in mine:
            ext = [max(ext[0], cx - x0), max(ext[1], x1 - cx), max(ext[2], cy - y0), max(ext[3], y1 - cy)]
        return ext


class Flow:
    """Small parts side by side, wrapping to a new line."""

    def __init__(self, block, width=115):
        self.b = block
        self.width = width
        self.parts = []

    def fix(self, sh):
        self.todo = [Ic(self.b, *p) for p in self.parts]
        return [ref for q in self.todo for ref in q.fix(sh)]

    def draw(self, x, y):
        sh = self.b.sh
        cx, cy, line, widest = 0, 0, 0, 0
        for q in self.todo:
            saved = (sh.items, sh.d.refs.copy(), sh.count, list(sh.d.parts))
            sh.items = []
            w, h = q.draw(0, 0)
            sh.items, sh.d.refs, sh.count, sh.d.parts = saved
            if cx and cx + w > self.width:
                cx, cy, line = 0, cy + line + 2.54, 0
            q.draw(x + cx, y + cy)
            cx += w + 2.54
            line = max(line, h)
            widest = max(widest, cx)
        return widest, cy + line


class Bus:
    """One side of a table of two-pin parts (Rows: the left or right pins; Strip: the upper or lower pins). A net with
    more than one pin on that side is drawn once: a rail across the table that the pins join, with a single label on
    its first pin. The rails lie side by side beyond the pin stubs (the shortest nearest the parts; nets whose rows
    do not overlap share a position) and all labels and power symbols stand in one line beyond the rails; a pin of another net crosses the
    rails without a junction. Power nets are not joined: every pin keeps its own symbol."""

    def __init__(self, nets):
        self.col = {}
        span = {}
        for i, n in enumerate(nets):
            if n != NC and n not in POWER_SYMBOLS:
                span.setdefault(n, []).append(i)
        taken = []          # per rail position: the row spans on it
        for n, rows in sorted(span.items(), key=lambda kv: (kv[1][-1] - kv[1][0], kv[1][0])):
            if len(rows) < 2:
                continue        # short rails nearest the parts: fewer crossings
            k = next((k for k, spans in enumerate(taken) if all(rows[-1] < a or rows[0] > b for a, b in spans)), len(taken))
            if k == len(taken):
                taken.append([])
            taken[k].append((rows[0], rows[-1]))
            self.col[n] = k
        self.n = len(taken)
        self.room = self.n * STUB
        self.pins = []

    def hook(self, pt, d, net):
        self.pins.append((pt, d, net))
        return STUB

    def draw(self, sh):
        if not self.pins:
            return
        d = self.pins[0][1]
        along = lambda pt: pt[0] * d[0] + pt[1] * d[1]
        at = lambda pt, u: (snap(pt[0] + d[0] * (u - along(pt)), 0.01), snap(pt[1] + d[1] * (u - along(pt)), 0.01))
        u0 = max(along(pt) for pt, _, _ in self.pins) + STUB
        end = u0 + self.room
        seen = {}
        for pt, _, net in self.pins:
            if net not in self.col:     # in line with the others beyond the rails; without rails a plain stub
                sh.attach(pt, d, net, stub=end - along(pt) if self.n else STUB)
                continue
            rail = at(pt, u0 + self.col[net] * STUB)
            sh.wire(pt, rail)
            members = sum(1 for _, _, n in self.pins if n == net)
            seen.setdefault(net, []).append(rail)
            i = len(seen[net])
            if i == 1:          # the first pin carries the label, in line with the others
                sh.attach(rail, d, net, stub=end - along(rail))
                sh.junction(*rail)
            else:
                sh.wire(seen[net][-2], rail)
                if i < members:
                    sh.junction(*rail)


TEXT_H = {0: ((0, -2.4, 90, None), (0, 2.6, 90, None)), 1: ((0, -2.4, 0, None), (0, 2.6, 0, None))}


def upright(a, b):
    """How a two-pin part on nets a (pin 1) and b stands: None for flat, else whether pin 1 is the lower pin. A part
    with one pin on GND stands with GND down; otherwise one with one pin on a supply net stands with that up."""
    if (a == 'GND') != (b == 'GND'):
        return a == 'GND'
    if a != 'GND' and (a in SUPPLY) != (b in SUPPLY):
        return b in SUPPLY
    return None


class Rows:
    """Two-pin parts drawn horizontally, one below the other. A part with one pin on GND or on a supply net is drawn
    upright instead (GND down, the supply up), in a strip beside or below the table: as a pull-up, a pull-down or a
    decoupling capacitor is usually drawn."""
    PITCH = 7.62

    def __init__(self, block):
        self.b = block
        self.parts = []

    def fix(self, sh):
        self.todo = [fixed(sh, p) for p in self.parts]
        return [p[-1]['ref'] for p in self.todo]

    def draw(self, x, y):
        sh = self.b.sh
        parts = self.todo
        how = dict(zip(map(id, parts), orient(parts)))
        flat_ = [p for p in parts if how[id(p)] is None]
        stand = [p for p in parts if how[id(p)] is not None]
        w = h = 0
        if flat_:
            w, h = self.table(flat_, x, y)
        if stand:           # parts on the same upper net side by side (and then on the same lower net)
            ends = {id(p): (p[4], p[3]) if how[id(p)] else (p[3], p[4]) for p in stand}
            tops = [ends[id(p)][0] for p in stand]
            downs = [ends[id(p)][1] for p in stand]
            stand.sort(key=lambda p: (tops.index(ends[id(p)][0]), downs.index(ends[id(p)][1])))
        flip = [bool(how[id(p)]) for p in stand]
        if stand and not flat_:
            w, h = draw_strip(sh, stand, x, y, flip=flip)
        elif stand:         # beside or below the table, in the number of lines that keeps the block compact
            cols = stacks(stand, flip)
            line = (max(self._len(t) for t in tops) + max(self._len(u) for u in downs) + 19      # height of one line
                    + (max(row + len(c) for c, row, _ in cols) - 1) * STACK)
            best = None
            for wrap in range(1, min(len(cols), 10) + 1):
                lines = math.ceil(len(cols) / wrap)
                for beside, bw, bh in ((True, w + 2.54 + wrap * 15.24, max(h, lines * line)),
                                       (False, max(w, wrap * 15.24), h + 2.54 + lines * line)):
                    cost = bw * bh + max(bw, bh) ** 2       # small, and neither very wide nor very high
                    if best is None or cost < best[0]:
                        best = (cost, beside, wrap)
            _, beside, wrap = best
            if beside:
                w2, h2 = draw_strip(sh, stand, x + w + 2.54, y, wrap=wrap, flip=flip)
                w, h = w + 2.54 + w2, max(h, h2)
            else:
                w2, h2 = draw_strip(sh, stand, x, y + h + 2.54, wrap=wrap, flip=flip)
                w, h = max(w, w2), h + 2.54 + h2
        return w, h

    def table(self, parts, x, y):
        sh = self.b.sh
        lmax = max(self._len(p[3]) for p in parts)
        rmax = max(self._len(p[4]) for p in parts)
        left, right = Bus([p[3] for p in parts]), Bus([p[4] for p in parts])
        cx = snap(x + lmax + left.room + STUB + 5.08, 2.54)
        for i, (lib_id, prefix, value, a, b, kw) in enumerate(parts):
            sym = sh.d.lib.get(lib_id)
            native_h = len({p['y'] for p in sym.pins}) == 1
            rot = 0 if native_h else 90
            # pin 1 must end up on the left
            one = next(p for p in sym.pins if p['num'] in ('1', 'A', 'K') or p is sym.pins[0])
            if rotate(one['x'], one['y'], rot)[0] > 0:
                rot = (rot + 180) % 360
            ta = 90 if rot in (90, 270) else 0
            text = ((0, -2.5, ta, None), (0, 2.7, ta, None))
            nets = {sym.pins[0]['num']: a, sym.pins[1]['num']: b}
            sh.part(lib_id, prefix, value, cx, snap(y + 5.08 + i * self.PITCH, 2.54), nets, rot=rot, text=text,
                    hook=lambda pt, d, net: (left if d[0] < 0 else right).hook(pt, d, net), **kw)
        left.draw(sh)
        right.draw(sh)
        return (cx - x) + 5.08 + STUB + right.room + rmax, len(parts) * self.PITCH + 2.54

    def _len(self, net):
        if net in POWER_SYMBOLS:
            return 4 + len(net) * CHAR
        return self.b.sh.label_len(net)


STACK = 12.7        # between the centres of two parts drawn one below the other


def orient(parts):
    """How each two-pin part of a table stands: None for flat, else whether pin 1 is the lower pin. Besides the parts
    that stand by themselves (see upright), a part between two signals stands in series with a standing part when
    one of its nets is the upper (or the lower) net of exactly one standing part and of no other part of the table: the
    upper resistor of a divider goes above the lower one."""
    flip = [upright(p[3], p[4]) for p in parts]
    plain = lambda n: n != NC and n != 'GND' and n not in POWER_SYMBOLS and n not in SUPPLY
    while True:         # in rounds, so that a part cannot go above one that was turned in the same round
        up = [None if f is None else p[4] if f else p[3] for p, f in zip(parts, flip)]
        down = [None if f is None else p[3] if f else p[4] for p, f in zip(parts, flip)]
        loose = [n for p, f in zip(parts, flip) if f is None for n in p[3:5]]
        turned = False
        for i, p in enumerate(parts):
            if flip[i] is not None or p[3] == p[4]:
                continue
            for n, lower in ((p[3], True), (p[4], True), (p[3], False), (p[4], False)):
                # lower: n becomes this part's lower net (it is the upper net of the part below)
                here, there = (up, down) if lower else (down, up)
                if plain(n) and (here.count(n) == 1 or lower and here.count(n) > 1) and there.count(n) == 0 \
                        and loose.count(n) == 1:
                    flip[i] = (n == p[3]) == lower
                    turned = True
                    break
        if not turned:
            return flip


def stacks(parts, flip=None):
    """Upright parts in columns, top to bottom: a part goes below another when its upper net is that part's lower
    net and no other lower pin of these parts is on that net (supply, resistor, LED, GND: one column). More parts
    hanging from that net stand in the next columns, one row down, and join it with a tee (a pull-up above a
    capacitor and a switch). Returns (column, row, parent) per column: the column a list of (part, flip), the row it
    starts on, and the index of the column it tees from (None: it starts at the top)."""
    if flip is None:
        flip = [bool(upright(p[3], p[4])) for p in parts]
    up = [p[4] if f else p[3] for p, f in zip(parts, flip)]
    down = [p[3] if f else p[4] for p, f in zip(parts, flip)]
    below, tees = {}, {}
    for i, n in enumerate(down):
        if n == NC or n == 'GND' or n in POWER_SYMBOLS or n in SUPPLY or down.count(n) != 1:
            continue
        js = [j for j, u in enumerate(up) if u == n and j != i]
        if js:
            below[i], tees[i] = js[0], js[1:]
    hung = set(below.values()) | {j for js in tees.values() for j in js}
    out = []

    def emit(i, row, parent):
        col = [i]
        while col[-1] in below and below[col[-1]] not in col:
            col.append(below[col[-1]])
        me = len(out)
        out.append(([(parts[k], flip[k]) for k in col], row, parent))
        for pos, k in enumerate(col):
            for j in tees.get(k, ()):
                emit(j, row + pos + 1, me)

    for i in range(len(parts)):
        if i not in hung:
            emit(i, 0, None)
    done = {id(q) for col, _, _ in out for q, _ in col}
    for i, p in enumerate(parts):       # (a ring of parts has no head)
        if id(p) not in done:
            emit(i, 0, None)
            done |= {id(q) for q, _ in out[-1][0]}
    return out


def draw_strip(sh, parts, x, y, pitch=15.24, wrap=10, flip=None):
    """Two-pin parts drawn upright, side by side, about `wrap` columns to a line: pin 1 up, but GND always down and
    otherwise a supply net always up (see upright). Parts in series stand in one column, wired pin to pin, and parts
    that hang from the net between them stand beside it (see stacks); that net gets a label only if it has more
    pins elsewhere."""
    def length(net):
        return 6 if net in POWER_SYMBOLS else sh.label_len(net)

    def ends(col):
        return (col[0][0][4] if col[0][1] else col[0][0][3]), (col[-1][0][3] if col[-1][1] else col[-1][0][4])

    cols = stacks(parts, flip)
    kids = {}           # (parent, row) -> the columns that tee from it
    for i, (col, row, parent) in enumerate(cols):
        if parent is not None:
            kids.setdefault((parent, row), []).append(i)
    lines = [[]]        # a column and the ones that tee from it stay on one line
    for i, (col, row, parent) in enumerate(cols):
        if parent is None and len(lines[-1]) >= wrap:
            lines.append([])
        lines[-1].append(i)
    total_h = widest = 0
    for line in lines:
        ups = [ends(cols[i][0])[0] for i in line if cols[i][2] is None]
        downs = [ends(cols[i][0])[1] for i in line]
        top, bot = Bus(ups), Bus(downs)
        cy = snap(y + total_h + max(length(n) for n in ups) + top.room + STUB + 5.08, 2.54)
        depth = max(cols[i][1] + len(cols[i][0]) for i in line)
        cx = x + 2.54
        drawn = {}          # column -> (x, pin ends inside the column top to bottom, its upper pin end)
        for i in line:
            col, row, parent = cols[i]
            mids = []
            head = []
            width = pitch
            for k, ((lib_id, prefix, value, a, b, kw), fl) in enumerate(col):
                sym = sh.d.lib.get(lib_id)
                native_v = len({p['x'] for p in sym.pins}) == 1
                rot = 0 if native_v else 90
                one = sym.pins[0]
                if (rotate(one['x'], one['y'], rot)[1] > 0) != fl:      # pin 1 up, unless flipped
                    rot = (rot + 180) % 360
                ta = 90 if rot in (90, 270) else 0
                just = None if ta else 'left' if rot == 0 else 'right'      # KiCad mirrors the text of a symbol turned over
                text = ((2.3, -1.3, ta, just), (2.3, 1.3, ta, just))
                if ta:      # rotated symbols: centred text to the right of the body
                    w = max(len(value), 3) * CHAR / 2
                    text = ((2.3 + 1.5, -1.3, ta, None), (2.3 + w, 1.3, ta, None))
                nets = {sym.pins[0]['num']: a, sym.pins[1]['num']: b}

                def hook(pt, d, net, k=k, col=col, parent=parent):
                    if d[1] < 0 and k == 0 and parent is None:
                        top.hook(pt, d, net)
                    elif d[1] < 0 and k == 0:
                        head.append(pt)
                    elif d[1] > 0 and k == len(col) - 1:
                        bot.hook(pt, d, net)
                    else:
                        mids.append((pt, net))
                    return STUB
                sh.part(lib_id, prefix, value, snap(cx, 2.54), cy + (row + k) * STACK, nets, rot=rot, text=text,
                        hook=hook, **kw)
            mids.sort(key=lambda m: m[0][1])
            drawn[i] = (snap(cx, 2.54), mids, head[0] if head else None)
            net = ends(col)[0]
            named = lambda n, pins: more(sh.d, n, pins)
            for m in range(len(mids) // 2):         # a label beside the wire between two parts
                if (i, row + m + 1) not in kids and named(mids[2 * m][1], 2):
                    width = max(width, snap(sh.label_len(mids[2 * m][1]) + 5.08, 2.54))
            if parent is not None and kids[parent, row][-1] == i and named(net, 2 + len(kids[parent, row])):
                width = max(width, snap(sh.label_len(net) + 5.08, 2.54))        # the label at the end of the tee
            cx = snap(cx, 2.54) + width
        for i in line:
            px, mids, _ = drawn[i]
            row = cols[i][1]
            for m, ((p1, net), (p2, _)) in enumerate(zip(mids[0::2], mids[1::2])):
                tee = kids.get((i, row + m + 1), [])
                mid = snap((p1[1] + p2[1]) / 2, 1.27)
                if not tee:
                    sh.wire(p1, p2)
                    if more(sh.d, net, 2):
                        sh.label(net, p1[0], mid, (1, 0))
                    continue
                yj = max(p1[1], min([mid] + [drawn[j][2][1] for j in tee]))
                at = (p1[0], yj)
                for a, b in ((p1, at), (at, p2)):
                    if a != b:
                        sh.wire(a, b)
                sh.junction(*at)
                for j in tee:
                    pt = drawn[j][2]
                    corner = (pt[0], yj)
                    sh.wire(at, corner)
                    if corner != pt:
                        sh.wire(corner, pt)
                    if j != tee[-1]:
                        sh.junction(*corner)
                    at = corner
                if more(sh.d, net, 2 + len(tee)):
                    sh.label(net, at[0], at[1], (1, 0))
        top.draw(sh)
        bot.draw(sh)
        widest = max(widest, cx - x - 2.54)
        total_h = (cy - y) + (depth - 1) * STACK + 5.08 + STUB + bot.room + max(length(n) for n in downs) + 2.54
    return widest, total_h


class Strip:
    PITCH = 15.24
    WRAP = 10

    def __init__(self, block):
        self.b = block
        self.parts = []

    def fix(self, sh):
        self.todo = [fixed(sh, p) for p in self.parts]
        return [p[-1]['ref'] for p in self.todo]

    def draw(self, x, y):
        return draw_strip(self.b.sh, self.todo, x, y, self.PITCH, self.WRAP) if self.todo else (0, 0)


class Note:
    def __init__(self, block, text):
        self.b, self.text = block, text

    def fix(self, sh):
        return []

    def draw(self, x, y):
        self.b.sh.text(self.text, x, y)
        lines = self.text.split('\n')
        return max(len(l) for l in lines) * 0.95 + 2, len(lines) * 2.1 + 1


class Gap:
    def __init__(self, block, h):
        self.h = h

    def fix(self, sh):
        return []

    def draw(self, x, y):
        return 0, self.h


class RefGap:
    """Takes a reference number where it stands in the drawing order (references are given as the sheets are drawn),
    so a removed part leaves its number unused and the later parts keep theirs."""
    def __init__(self, block, prefix):
        self.b, self.prefix = block, prefix

    def fix(self, sh):
        sh.d.ref(self.prefix)
        return []

    def draw(self, x, y):
        return 0, 0


# ---------------------------------------------------------------------------------------------
# Root sheet and files
# ---------------------------------------------------------------------------------------------

def root_tree(design, notes):
    m = design.meta
    items = []
    n = [0]

    def nid(kind):
        n[0] += 1
        return uid('root', kind, n[0])

    def text(s, x, y, size=1.27, bold=False):
        f = font(size)
        if bold:
            f.append(S('bold', yes(True)))
        items.append(S('text', s, S('exclude_from_sim', yes(False)), S('at', x, y, 0),
                       S('effects', f, S('justify', Sym('left'), Sym('top'))), S('uuid', nid('text'))))

    text(m['title'], 20.32, 17.78, size=4, bold=True)
    text(notes, 20.32, 27.94)
    x, y = 20.32, 124.46
    for sh in design.sheets:
        def prop(key, val, py, just):
            return S('property', key, val, S('at', x, py, 0), S('show_name', yes(False)), S('do_not_autoplace', yes(False)),
                     S('effects', font(), S('justify', Sym('left'), Sym(just))))
        items.append(S('sheet', S('at', x, y), S('size', 50.8, 15.24), S('exclude_from_sim', yes(False)), S('in_bom', yes(True)),
                       S('on_board', yes(True)), S('dnp', yes(False)), S('fields_autoplaced', yes(True)),
                       S('stroke', S('width', 0.1524), S('type', Sym('solid'))), S('fill', S('color', 0, 0, 0, 0.0)),
                       S('uuid', sh.uuid), prop('Sheetname', '%d %s' % (sh.page - 1, sh.title), y - 0.7, 'bottom'),
                       prop('Sheetfile', sh.name + '.kicad_sch', y + 15.9, 'top'),
                       S('instances', S('project', design.project, S('path', '/%s' % NS, S('page', str(sh.page)))))))
        x += 60.96
        if x > 220:
            x, y = 20.32, y + 30.48
    return S('kicad_sch', S('version', 20260306), S('generator', 'eeschema'), S('generator_version', '10.0'), S('uuid', str(NS)),
             S('paper', 'A3'), S('title_block', S('title', m['title']), S('date', m['date']), S('rev', m['rev']), S('company', m['company'])),
             S('lib_symbols'), *items, S('sheet_instances', S('path', '/', S('page', '1'))), S('embedded_fonts', yes(False)))


DROP_V7 = {'show_name', 'do_not_autoplace', 'in_pos_files', 'duplicate_pin_numbers_are_jumpers', 'embedded_fonts',
           'exclude_from_sim', 'body_style', 'generator_version', 'embedded_files', 'jumper_pin_groups'}


def to_v7(x, parent=None):
    """The same tree in the KiCad 7 file format."""
    if not isinstance(x, list):
        return x
    head = x[0]
    out = []
    hidden = False
    for e in x:
        if isinstance(e, list) and e:
            if e[0] in DROP_V7 or (e[0] == 'property' and isinstance(e[1], Sym)):
                continue
            if head == 'sheet' and e[0] in ('in_bom', 'on_board', 'dnp'):
                continue
            if e[0] == 'hide':
                hidden = hidden or (len(e) > 1 and e[1] == 'yes')
                continue
            if e[0] in ('bold', 'italic'):
                if e[1] == 'yes':
                    out.append(Sym(e[0]))
                continue
            if e[0] == 'fields_autoplaced':
                out.append(S('fields_autoplaced'))
                continue
            if e[0] == 'power':
                out.append(S('power'))
                continue
            if e[0] == 'version' and head in ('kicad_sch', 'kicad_symbol_lib'):
                out.append(S('version', 20230121))
                continue
            if e[0] == 'generator':
                out.append(S('generator', Sym('eeschema')))
                continue
            out.append(to_v7(e, head))
        else:
            out.append(e)
    if hidden:
        if head == 'property':
            eff = first(out, 'effects')
            if eff is None:
                eff = S('effects', font())
                out.append(eff)
            eff.append(Sym('hide'))
        elif head == 'pin':
            at = next(i for i, e in enumerate(out) if isinstance(e, list) and e[0] == 'length')
            out.insert(at + 1, Sym('hide'))
        else:
            out.append(Sym('hide'))
    return out


def write(design, outdir, notes, v7=False):
    os.makedirs(outdir, exist_ok=True)
    def conv(tree):
        if not v7:
            return tree
        tree = to_v7(tree)
        for sym in find(first(tree, 'lib_symbols'), 'symbol'):       # KiCad 7 names a power net after the pin
            if first(sym, 'power'):
                value = next(p[2] for p in find(sym, 'property') if p[1] == 'Value')
                for unit in find(sym, 'symbol'):
                    for pin in find(unit, 'pin'):
                        if pin[1] == 'power_in':
                            first(pin, 'name')[1] = value
                            if 'hide' not in pin:
                                pin.insert(5, Sym('hide'))
        return tree
    for sh in design.sheets:
        open(os.path.join(outdir, sh.name + '.kicad_sch'), 'w').write(dump(conv(sh.tree())) + '\n')
    open(os.path.join(outdir, design.project + '.kicad_sch'), 'w').write(dump(conv(root_tree(design, notes))) + '\n')


def build(design, describe):
    """Two passes: the first finds which nets cross sheets (those become global labels)."""
    for _ in range(2):
        design.reset()
        describe(design)
        for sh in design.sheets:
            sh.render()
        design.settle_globals()
    return design
