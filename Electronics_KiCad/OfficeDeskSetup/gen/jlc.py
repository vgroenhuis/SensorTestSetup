"""Production files for JLCPCB / JLCDFM from the routed board (run with KiCad's Python, KiCad closed or the board saved):

    "C:/Program Files/KiCad/10.0/bin/python.exe" gen/jlc.py [--out production] [--holder keystone]

The default follows bom.csv (MYOUNG). The Keystone option changes both the BOM and placement
rotation for BT1–BT3 and defaults to a separate production-keystone directory.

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
import json
import math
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
    ap.add_argument('--out')
    ap.add_argument('--holder', choices=('myoung', 'keystone'), default='myoung',
                    help='Select the 18650 holder for all three positions.')
    args = ap.parse_args()
    cli = os.path.join(os.path.dirname(sys.executable), 'kicad-cli.exe' if os.name == 'nt' else 'kicad-cli')
    pcb = os.path.join(here, NAME + '.kicad_pcb')
    folder = 'production-keystone' if args.holder == 'keystone' else 'production'
    out = os.path.abspath(args.out or os.path.join(here, folder))
    with open(os.path.join(here, 'bom.csv'), encoding='utf-8-sig', newline='') as f:
        parts = [r for r in csv.DictReader(f) if r['LCSC'].strip() and not r['DNP'].strip()]
    holders = [r for r in parts if r['Reference'] in ('BT1', 'BT2', 'BT3')]
    if len(holders) != 3 or any(r['Footprint'] != 'OfficeDeskSetup:BatteryHolder_18650_MYOUNG_B1BA002_Keystone_1042'
                                or r['LCSC'] != 'C2988620' for r in holders):
        sys.exit('Expected three dual-footprint MYOUNG holders. Check bom.csv before exporting.')
    if args.holder == 'keystone':
        for r in holders:
            r['LCSC'] = 'C5249310'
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
        # JLCPCB places its own (EasyEDA) footprint: another zero rotation and the centre of the pads as the origin.
        # jlc_place.json: LCSC part -> [rotation, dx, dy], fitted pad by pad, seen from the part's side with KiCad's
        # footprint at 0 degrees (mm, y down). On the bottom the rotation counts as seen from below.
        with open(os.path.join(here, 'gen', 'jlc_place.json'), encoding='utf-8') as f2:
            table = json.load(f2)
        lcsc_of, unknown = {r['Reference']: r['LCSC'].strip() for r in parts}, []
        for r in sorted(rows, key=lambda r: natural(r['Ref'])):
            if lcsc_of[r['Ref']] not in table:
                unknown.append(r['Ref'])
            rel, dx, dy = table.get(lcsc_of[r['Ref']], (0, 0, 0))
            top = r['Side'] == 'top'
            base = float(r['Rot']) if top else 180 - float(r['Rot'])
            a = math.radians(base)
            x, y = dx * math.cos(a) + dy * math.sin(a), -dx * math.sin(a) + dy * math.cos(a)
            w.writerow([r['Ref'], '%.4fmm' % (float(r['PosX']) + (x if top else -x)), '%.4fmm' % (float(r['PosY']) - y),
                        'Top' if top else 'Bottom', '%g' % ((base + rel) % 360)])
    if unknown:
        print('no rotation in jlc_place.json, KiCad values used:', ', '.join(unknown))
    missing = sorted(place - {r['Ref'] for r in rows}, key=natural)
    sides = collections.Counter(r['Side'] for r in rows)
    print('%d gerber and drill files -> %s' % (len(os.listdir(gdir)), zname))
    print('BOM: %d lines, %d parts; CPL: %d parts (%d top, %d bottom)'
          % (len(groups), len(parts), len(rows), sides['top'], sides['bottom']))
    if missing:
        print('in the BOM but without a position: ' + ' '.join(missing))


if __name__ == '__main__':
    main()
