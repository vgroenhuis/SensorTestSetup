"""Production files for JLCPCB / JLCDFM from the routed board (run with KiCad's Python, KiCad closed or the board saved):

    "C:/Program Files/KiCad/10.0/bin/python.exe" gen/jlc.py [--out production]

Writes into the output folder:
    OfficeDeskSetup-gerbers.zip   Gerbers (Protel extensions) of the 4 copper layers, mask, paste, silk and outline,
                                  with the Excellon drill files (PTH and NPTH apart, mm, oval holes in alternate mode)
    OfficeDeskSetup-bom.csv       Comment, Designator, Footprint, LCSC Part #: parts with an LCSC number, not DNP
    OfficeDeskSetup-cpl.csv       Designator, Mid X, Mid Y, Layer, Rotation of the same parts
    gerbers/                      the unzipped files, to look at

The BOM comes from bom.csv (written by gen/make.py); parts without an LCSC number (solder jumpers, test points, net
ties, touch pads, mounting holes) are not components and are left out of BOM and CPL. Rotations are KiCad's: JLCPCB
turns some packages differently, so check every part in their placement preview.
"""
import argparse
import collections
import csv
import os
import re
import shutil
import subprocess
import sys
import zipfile

NAME = 'OfficeDeskSetup'
LAYERS = 'F.Cu,In1.Cu,In2.Cu,B.Cu,F.Paste,B.Paste,F.SilkS,B.SilkS,F.Mask,B.Mask,Edge.Cuts'


def natural(ref):
    m = re.match(r'([A-Za-z]+)(\d+)', ref)
    return (m.group(1), int(m.group(2))) if m else (ref, 0)


def main():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description='Gerbers, drill files, BOM and CPL for JLCPCB.')
    ap.add_argument('--out', default=os.path.join(here, 'production'))
    args = ap.parse_args()
    cli = os.path.join(os.path.dirname(sys.executable), 'kicad-cli.exe' if os.name == 'nt' else 'kicad-cli')
    pcb = os.path.join(here, NAME + '.kicad_pcb')
    out = os.path.abspath(args.out)
    gdir = os.path.join(out, 'gerbers')
    shutil.rmtree(gdir, ignore_errors=True)
    os.makedirs(gdir)

    def run(*a):
        r = subprocess.run([cli] + list(a), capture_output=True, text=True)
        if r.returncode:
            sys.exit(r.stdout + r.stderr)

    run('pcb', 'export', 'gerbers', '-o', gdir + os.sep, '--layers', LAYERS, '--no-x2', '--no-netlist',
        '--subtract-soldermask', '--check-zones', pcb)
    run('pcb', 'export', 'drill', '-o', gdir + os.sep, '--format', 'excellon', '--excellon-units', 'mm',
        '--excellon-zeros-format', 'decimal', '--excellon-oval-format', 'alternate', '--excellon-separate-th',
        '--drill-origin', 'absolute', pcb)
    for f in os.listdir(gdir):
        if f.endswith('.gbrjob'):
            os.remove(os.path.join(gdir, f))
    zname = os.path.join(out, NAME + '-gerbers.zip')
    with zipfile.ZipFile(zname, 'w', zipfile.ZIP_DEFLATED) as z:
        for f in sorted(os.listdir(gdir)):
            z.write(os.path.join(gdir, f), f)

    with open(os.path.join(here, 'bom.csv'), encoding='utf-8-sig', newline='') as f:
        parts = [r for r in csv.DictReader(f) if r['LCSC'].strip() and not r['DNP'].strip()]
    place = {r['Reference'] for r in parts}
    groups = collections.OrderedDict()
    for r in parts:                                  # one line per LCSC part: JLCPCB warns about a part on two lines
        groups.setdefault(r['LCSC'].strip(), []).append(r)
    with open(os.path.join(out, NAME + '-bom.csv'), 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['Comment', 'Designator', 'Footprint', 'LCSC Part #'])
        for lcsc, rows in groups.items():
            values = list(collections.OrderedDict((r['Value'], 1) for r in rows))
            w.writerow([' / '.join(values) if len(values) <= 3 else '%s (+%d more)' % (values[0], len(values) - 1),
                        ','.join(sorted((r['Reference'] for r in rows), key=natural)),
                        rows[0]['Footprint'].split(':')[-1], lcsc])

    pos = os.path.join(out, 'pos.csv')
    run('pcb', 'export', 'pos', '-o', pos, '--format', 'csv', '--units', 'mm', '--side', 'both', '--exclude-dnp', pcb)
    with open(pos, encoding='utf-8', newline='') as f:
        rows = [r for r in csv.DictReader(f) if r['Ref'] in place]
    os.remove(pos)
    with open(os.path.join(out, NAME + '-cpl.csv'), 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['Designator', 'Mid X', 'Mid Y', 'Layer', 'Rotation'])
        for r in sorted(rows, key=lambda r: natural(r['Ref'])):
            w.writerow([r['Ref'], '%.4fmm' % float(r['PosX']), '%.4fmm' % float(r['PosY']),
                        'Top' if r['Side'] == 'top' else 'Bottom', '%g' % float(r['Rot'])])
    missing = sorted(place - {r['Ref'] for r in rows}, key=natural)
    sides = collections.Counter(r['Side'] for r in rows)
    print('%d gerber and drill files -> %s' % (len(os.listdir(gdir)), zname))
    print('BOM: %d lines, %d parts; CPL: %d parts (%d top, %d bottom)'
          % (len(groups), len(parts), len(rows), sides['top'], sides['bottom']))
    if missing:
        print('in the BOM but without a position: ' + ' '.join(missing))


if __name__ == '__main__':
    main()
