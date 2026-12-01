import os, sys, json, math, re
from os.path import join

ERRS = ['#DIV/0!', '#VALUE!', '#REF!', '#NAME?', '#N/A', '#NUM!', '#CIRC!']


class Err:
    __slots__ = ('e',)

    def __init__(self, e):
        self.e = e


E = {c: Err(c) for c in ERRS}
DIV0, VAL, REF, NAME, NA, NUM, CIRC = (E[c] for c in ERRS)

TOK = re.compile(r'\s*(?:(\d+(?:\.\d+)?)|("(?:[^"]|"")*")'
                 r'|(\$?[A-Za-z]\$?\d+(?::\$?[A-Za-z]\$?\d+)?)(?![\w.(])'
                 r'|([A-Za-z_][\w.]*)|(<>|<=|>=|[-+*/^&=<>%(),]))')

NUMRE = re.compile(r'^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$')
CELLRE = re.compile(r'^-?\d+(\.\d+)?$')
IDRE = re.compile(r'^[A-Za-z]\d+$')

FUNCS = ('SUM', 'AVERAGE', 'MIN', 'MAX', 'COUNT', 'IF', 'VLOOKUP', 'INDEX',
         'MATCH', 'CONCAT', 'LEFT', 'RIGHT', 'LEN', 'DATE', 'YEAR', 'MONTH', 'DAY')
REFS = ('SUM', 'AVERAGE', 'MIN', 'MAX', 'COUNT', 'CONCAT')


def numstr(x):
    if x != x or x in (float('inf'), float('-inf')):
        return '0'
    if x == 0:
        return '0'
    if x == int(x) and abs(x) < 1e21:
        return str(int(x))
    s = repr(float(x))
    m = re.match(r'^([-0-9.]+)e([+-])0*(\d+)$', s)
    if m:
        s = '%se%s%s' % (m.group(1), m.group(2), m.group(3))
    return s


def totext_num(x):
    s = '%.15g' % x
    return numstr(float(s))


def err(v):
    return v if isinstance(v, Err) else None


def num(v):
    if isinstance(v, Err):
        return v
    if v is None:
        return 0.0
    if v is True:
        return 1.0
    if v is False:
        return 0.0
    if isinstance(v, float) or isinstance(v, int):
        return float(v)
    s = v.strip()
    pct = s.endswith('%')
    if pct:
        s = s[:-1]
    if not NUMRE.match(s):
        return VAL
    f = float(s)
    return f / 100 if pct else f


def text(v):
    if isinstance(v, Err):
        return v
    if v is None:
        return ''
    if v is True:
        return 'TRUE'
    if v is False:
        return 'FALSE'
    if isinstance(v, str):
        return v
    return totext_num(v)


def boolean(v):
    if isinstance(v, Err):
        return v
    if v is True or v is False:
        return v
    if v is None:
        return False
    if isinstance(v, str):
        u = v.upper()
        if u == 'TRUE':
            return True
        if u == 'FALSE':
            return False
        return VAL
    return v != 0


def integer(v):
    n = num(v)
    if isinstance(n, Err):
        return n
    return float(math.trunc(n))


def rank(v):
    if isinstance(v, bool):
        return 2
    if isinstance(v, str):
        return 1
    return 0


def cmpvals(a, b):
    r1, r2 = rank(a), rank(b)
    if r1 != r2:
        return -1 if r1 < r2 else 1
    if r1 == 2:
        return (a > b) - (a < b)
    if r1 == 1:
        x, y = a.lower(), b.lower()
        return -1 if x < y else (1 if x > y else 0)
    return -1 if a < b else (1 if a > b else 0)


def coerce_pair(a, b):
    an, bn = a is None, b is None
    if an and bn:
        return 0.0, 0.0
    if an:
        return (0.0 if rank(b) == 0 else ('' if rank(b) == 1 else False)), b
    if bn:
        return a, (0.0 if rank(a) == 0 else ('' if rank(a) == 1 else False))
    return a, b


def d_civil(y, m, d):
    y -= 1 if m <= 2 else 0
    era = y // 400 if y >= 0 else -((-y + 399) // 400)
    era = (y - (y % 400)) // 400 if y >= 0 else int(math.floor(y / 400))
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def c_civil(z):
    z += 719468
    era = int(math.floor(z / 146097))
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + (3 if mp < 10 else -9)
    return (yoe + era * 400 + (1 if m <= 2 else 0), m, d)


EPOCH = d_civil(1899, 12, 30)
SMIN, SMAX = 61, 2958465


class Sheet:
    def __init__(self, cells):
        self.cells = cells
        self.cache = {}
        self.busy = set()
        self.cyc = self.find_cycles()

    def find_cycles(self):
        deps = {}
        for k, c in self.cells.items():
            if isinstance(c, tuple):
                deps[k] = set(d for d in refs_of(c) if d in self.cells)
        out = set()
        for start in deps:
            seen = set()
            stack = [start]
            while stack:
                n = stack.pop()
                for m in deps.get(n, ()):
                    if m == start:
                        out.add(start)
                        stack = []
                        break
                    if m not in seen:
                        seen.add(m)
                        stack.append(m)
        return out

    def value(self, key):
        if key in self.cyc:
            return CIRC
        if not isinstance(self.cells.get(key), tuple):
            return self.cells.get(key)
        if key in self.busy:
            return CIRC
        if key in self.cache:
            return self.cache[key]
        self.busy.add(key)
        v = self.eval(self.cells[key])
        self.busy.discard(key)
        self.cache[key] = v
        return v

    def cells_of(self, rng):
        (c1, r1), (c2, r2) = rng
        out = []
        for r in range(min(r1, r2), max(r1, r2) + 1):
            for c in range(min(c1, c2), max(c1, c2) + 1):
                out.append(self.value(r * 32 + c))
        return out

    def eval(self, n):
        k = n[0]
        if k == 'l':
            return n[1]
        if k == 'g':
            if n[2]:
                c, r = n[1][1]
                return self.value(r * 32 + c)
            return self.cells_of(n[1])
        if k == 'b':
            return self.binop(n[1], n[2], n[3])
        if k == 'n':
            v = num(self.eval(n[2]))
            if isinstance(v, Err):
                return v
            return -v if n[1] == '-' else v
        if k == 'p':
            v = num(self.eval(n[1]))
            if isinstance(v, Err):
                return v
            return v / 100
        if k == 'f':
            return self.call(n[1], n[2])
        return VAL

    def binop(self, o, ln, rn):
        a = self.eval(ln)
        if o == '&':
            if isinstance(a, Err):
                return a
            b = self.eval(rn)
            if isinstance(b, Err):
                return b
            return text(a) + text(b)
        if o in ('=', '<>', '<', '>', '<=', '>='):
            if isinstance(a, Err):
                return a
            if isinstance(a, list):
                return VAL
            b = self.eval(rn)
            if isinstance(b, Err):
                return b
            if isinstance(b, list):
                return VAL
            x, y = coerce_pair(a, b)
            c = cmpvals(x, y)
            if o == '=':
                return c == 0
            if o == '<>':
                return c != 0
            if o == '<':
                return c < 0
            if o == '>':
                return c > 0
            if o == '<=':
                return c <= 0
            return c >= 0
        if isinstance(a, Err):
            return a
        if isinstance(a, list):
            return VAL
        b = self.eval(rn)
        if isinstance(b, Err):
            return b
        if isinstance(b, list):
            return VAL
        x, y = num(a), num(b)
        if isinstance(x, Err):
            return x
        if isinstance(y, Err):
            return y
        if o == '+':
            r = x + y
        elif o == '-':
            r = x - y
        elif o == '*':
            r = x * y
        elif o == '/':
            if y == 0:
                return DIV0
            r = x / y
        else:
            if x == 0 and y == 0:
                return NUM
            if x == 0 and y < 0:
                return DIV0
            if x < 0 and y != int(y):
                return NUM
            try:
                r = math.pow(x, y)
            except (OverflowError, ValueError):
                return NUM
        if r != r or r in (float('inf'), float('-inf')):
            return NUM
        return r

    def arg(self, n):
        v = self.eval(n)
        return v

    def call(self, name, args):
        if name not in FUNCS:
            return NAME
        if name in REFS:
            vals = []
            for a in args:
                v = self.arg(a)
                if isinstance(v, list):
                    vals.append(v)
                else:
                    vals.append(v)
            return self.agg(name, vals, args)
        fn = getattr(self, 'f_' + name.lower())
        return fn(args, )

    def agg(self, name, vals, args):
        if name == 'CONCAT':
            out = ''
            for v in vals:
                if isinstance(v, list):
                    for x in v:
                        if isinstance(x, Err):
                            return x
                        out += text(x)
                else:
                    if isinstance(v, Err):
                        return v
                    out += text(v)
            return out
        if name == 'COUNT':
            c = 0
            for v in vals:
                if isinstance(v, list):
                    for x in v:
                        if isinstance(x, bool) or isinstance(x, Err):
                            continue
                        if isinstance(x, (int, float)):
                            c += 1
                else:
                    if isinstance(v, Err):
                        continue
                    if isinstance(v, bool) or isinstance(v, (int, float)):
                        c += 1
                        continue
                    if isinstance(v, str) and not isinstance(num(v), Err):
                        c += 1
            return float(c)
        nums = []
        for v in vals:
            if isinstance(v, list):
                for x in v:
                    if isinstance(x, Err):
                        return x
                    if isinstance(x, bool) or x is None:
                        continue
                    if isinstance(x, (int, float)):
                        nums.append(float(x))
            else:
                if isinstance(v, Err):
                    return v
                x = num(v)
                if isinstance(x, Err):
                    return x
                nums.append(x)
        if name == 'SUM':
            s = 0.0
            for x in nums:
                s += x
                if s in (float('inf'), float('-inf')) or s != s:
                    return NUM
            return s
        if name == 'AVERAGE':
            if not nums:
                return DIV0
            return sum(nums) / len(nums)
        if name == 'MIN':
            return min(nums) if nums else 0.0
        return max(nums) if nums else 0.0

    def f_if(self, args):
        if len(args) < 2 or len(args) > 3:
            return VAL
        c = boolean(self.arg(args[0]))
        if isinstance(c, Err):
            return c
        if c:
            return self.arg(args[1])
        if len(args) == 3:
            return self.arg(args[2])
        return False

    def lookup(self, val, cells, typ):
        best = None
        for i, x in enumerate(cells):
            if x is None or isinstance(x, Err):
                continue
            if rank(x) != rank(val):
                continue
            c = cmpvals(x, val)
            if typ == 0:
                if c == 0:
                    return i
            elif typ == 1:
                if c <= 0:
                    best = i
                else:
                    return best
            else:
                if c >= 0:
                    best = i
                else:
                    return best
        return best

    def f_vlookup(self, args):
        if len(args) < 3 or len(args) > 4:
            return VAL
        val = self.arg(args[0])
        if isinstance(val, Err):
            return val
        if val is None:
            return NA
        if isinstance(val, list):
            return VAL
        tab = self.arg(args[1])
        if not isinstance(tab, list):
            return VAL
        col = integer(self.arg(args[2]))
        if isinstance(col, Err):
            return col
        approx = True
        if len(args) == 4:
            b = boolean(self.arg(args[3]))
            if isinstance(b, Err):
                return b
            approx = b
        ref = args[1]
        (c1, r1), (c2, r2) = ref[1]
        w = abs(c2 - c1) + 1
        h = abs(r2 - r1) + 1
        if col < 1:
            return VAL
        if col > w:
            return REF
        first = [tab[r * w] for r in range(h)]
        i = self.lookup(val, first, 1 if approx else 0)
        if i is None:
            return NA
        return tab[i * w + int(col) - 1]

    def f_index(self, args):
        if len(args) < 2 or len(args) > 3:
            return VAL
        rng = self.arg(args[0])
        if not isinstance(rng, list):
            return VAL
        (c1, r1), (c2, r2) = args[0][1]
        w = abs(c2 - c1) + 1
        h = abs(r2 - r1) + 1
        r = integer(self.arg(args[1]))
        if isinstance(r, Err):
            return r
        if len(args) == 3:
            c = integer(self.arg(args[2]))
        elif h == 1 and w > 1:
            c, r = r, 1.0
        else:
            c = 1.0
        if isinstance(c, Err):
            return c
        if r < 1 or c < 1:
            return VAL
        if r > h or c > w:
            return REF
        return rng[(int(r) - 1) * w + int(c) - 1]

    def f_match(self, args):
        if len(args) < 2 or len(args) > 3:
            return VAL
        val = self.arg(args[0])
        if isinstance(val, Err):
            return val
        if val is None:
            return NA
        if isinstance(val, list):
            return VAL
        cells = self.arg(args[1])
        if not isinstance(cells, list):
            return VAL
        (c1, r1), (c2, r2) = args[1][1]
        if abs(r2 - r1) + 1 > 1 and abs(c2 - c1) + 1 > 1:
            return NA
        typ = 1
        if len(args) == 3:
            t = num(self.arg(args[2]))
            if isinstance(t, Err):
                return t
            typ = 1 if t > 0 else (0 if t == 0 else -1)
        i = self.lookup(val, cells, typ)
        if i is None:
            return NA
        return float(i + 1)

    def f_concat(self, args):
        return self.agg('CONCAT', [self.arg(a) for a in args], args)

    def f_left(self, args):
        return self.lr(args, 0)

    def f_right(self, args):
        return self.lr(args, 1)

    def lr(self, args, right):
        if len(args) < 1 or len(args) > 2:
            return VAL
        t = self.arg(args[0])
        if isinstance(t, list):
            return VAL
        t = text(t)
        if isinstance(t, Err):
            return t
        n = 1.0
        if len(args) == 2:
            n = integer(self.arg(args[1]))
            if isinstance(n, Err):
                return n
        if n < 0:
            return VAL
        n = int(n)
        return t[-n:] if right and n else (t if not right and n >= len(t) else ('' if not n else t[:n]))

    def f_len(self, args):
        if len(args) != 1:
            return VAL
        t = self.arg(args[0])
        if isinstance(t, list):
            return VAL
        t = text(t)
        if isinstance(t, Err):
            return t
        return float(len(t))

    def f_date(self, args):
        if len(args) != 3:
            return VAL
        vs = []
        for a in args:
            v = integer(self.arg(a))
            if isinstance(v, Err):
                return v
            vs.append(int(v))
        y = vs[0]
        if y < 1900 or y > 9999:
            return NUM
        m0 = vs[1] - 1
        y += m0 // 12
        m = m0 % 12 + 1
        s = d_civil(y, m, 1) + vs[2] - 1 - EPOCH
        if s < SMIN or s > SMAX:
            return NUM
        return float(s)

    def serial(self, args, k):
        if len(args) != 1:
            return VAL
        v = num(self.arg(args[0]))
        if isinstance(v, Err):
            return v
        s = math.floor(v)
        if s < SMIN or s > SMAX:
            return NUM
        y, m, d = c_civil(int(s) + EPOCH)
        return float((y, m, d)[k])

    def f_year(self, args):
        return self.serial(args, 0)

    def f_month(self, args):
        return self.serial(args, 1)

    def f_day(self, args):
        return self.serial(args, 2)


def refs_of(n):
    out = []
    if n[0] == 'g':
        (c1, r1), (c2, r2) = n[1]
        for r in range(min(r1, r2), max(r1, r2) + 1):
            for c in range(min(c1, c2), max(c1, c2) + 1):
                out.append(r * 32 + c)
    elif n[0] in ('b',):
        out += refs_of(n[2]) + refs_of(n[3])
    elif n[0] in ('n', 'p'):
        out += refs_of(n[2] if n[0] == 'n' else n[1])
    elif n[0] == 'f':
        for a in n[2]:
            out += refs_of(a)
    return out


def at(s):
    s = s.replace('$', '')
    i = 1 if len(s) > 2 and s[1].isalpha() is False else 1
    m = re.match(r'([A-Za-z])(\d+)$', s)
    return (ord(m.group(1).upper()) - 64, int(m.group(2)))


def parse(src):
    ts = []
    i = 0
    pos = 0
    while pos < len(src):
        m = TOK.match(src, pos)
        if not m:
            break
        ts.append(m.groups())
        pos = m.end()
    idx = [0]

    def op(v):
        return idx[0] < len(ts) and ts[idx[0]][4] == v

    def nxt():
        idx[0] += 1

    def binl(inner, ops):
        def f():
            a = inner()
            while op_any(ops):
                o = ts[idx[0]][4]
                nxt()
                a = ('b', o, a, inner())
            return a
        return f

    def op_any(ops):
        return idx[0] < len(ts) and ts[idx[0]][4] in ops

    def prim():
        if idx[0] >= len(ts):
            return ('l', 0.0)
        t = ts[idx[0]]
        nxt()
        if t[0]:
            return ('l', float(t[0]))
        if t[1]:
            return ('l', t[1][1:-1].replace('""', '"'))
        if t[2]:
            parts = t[2].replace('$', '').split(':')
            p = at(parts[0])
            q = at(parts[1]) if len(parts) > 1 else p
            return ('g', (p, q), parts[0] == (parts[1] if len(parts) > 1 else parts[0]))
        if t[3]:
            w = t[3].upper()
            if not op('('):
                if w == 'TRUE':
                    return ('l', True)
                if w == 'FALSE':
                    return ('l', False)
                return ('l', NAME)
            nxt()
            args = []
            if not op(')'):
                while True:
                    args.append(cmp_())
                    if op(','):
                        nxt()
                        continue
                    break
            if op(')'):
                nxt()
            return ('f', w, args)
        e = cmp_()
        if op(')'):
            nxt()
        return e

    def un():
        if op('-') or op('+'):
            o = ts[idx[0]][4]
            nxt()
            return ('n', o, un())
        return prim()

    def pct():
        a = un()
        while op('%'):
            nxt()
            a = ('p', a)
        return a

    pow_ = binl(pct, ('^',))
    mul = binl(pow_, ('*', '/'))
    add = binl(mul, ('+', '-'))
    cat = binl(add, ('&',))
    cmp_ = binl(cat, ('=', '<>', '<', '>', '<=', '>='))
    return cmp_()


def read_workbook(p):
    cells = {}
    order = []
    with open(p, encoding='utf-8') as f:
        for line in f.read().split('\n'):
            if not line:
                continue
            ref, s = line.split('\t', 1)
            c, r = at(ref)
            k = r * 32 + c
            if s[:1] == '=':
                cells[k] = parse(s[1:])
                order.append((k, ref))
            elif s[:1] == "'":
                cells[k] = s[1:]
            elif s == 'TRUE':
                cells[k] = True
            elif s == 'FALSE':
                cells[k] = False
            elif CELLRE.match(s):
                cells[k] = float(s)
            else:
                cells[k] = s
    return cells, order


def fmt(v):
    if isinstance(v, Err):
        return v.e
    if v is True:
        return 'TRUE'
    if v is False:
        return 'FALSE'
    if v is None:
        return '0'
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    return numstr(float(v))


def main():
    I = os.environ.get('MAKEFUN_INPUT_DIR') or '/input'
    O = os.environ.get('MAKEFUN_OUTPUT_DIR') or '/output'
    for d in sorted(os.listdir(I)):
        p = join(I, d, 'workbook.txt')
        if not os.path.isfile(p):
            continue
        cells, order = read_workbook(p)
        sh = Sheet(cells)
        os.makedirs(join(O, d), exist_ok=True)
        with open(join(O, d, 'values.txt'), 'w', encoding='utf-8') as f:
            for k, ref in order:
                f.write('%s\t%s\n' % (ref, fmt(sh.value(k))))


if __name__ == '__main__':
    main()
