# OfficeDeskSetup PCB repair handoff

## Holder revision after 3f2c237

The assembly outputs below supersede the earlier exports. BT1–BT3 now share a dual footprint.
Use `production/` for MYOUNG C2988620 or `production-keystone/` for Keystone C5249310.
Keep BOM and CPL together. See [holder geometry and orientation](SCHEMATIC_NOTES.md#bt1bt3-dual-18650-holder)
before ordering. The slot required local changes to LED_5V, CHG_ACDRV2, C134 and its ground connection.
The electrical netlist is unchanged. The earlier manufacturing hold still applies.

## Revision checkpoint after e167e00

This checkpoint supersedes the original baseline and concurrent-work notice below. The AS5600 work was committed in e167e00. U43 is now on channel 7. The following PCB edits are in the working tree. Start with the root files and preserve them.

- Added C133–C138 in the generator, schematic, BOM and PCB. New 100 nF bypass capacitors are about 4.3–4.8 mm from U6 centre. C133/C134 add 20 µF nominal to CHG_VBUS and C135 adds 10 µF to PMID. Supply and ground routing was changed locally. Verify bias derating, inrush and the full switching loops. The original C10/C11 bootstrap placement remains a concern.
- Corrected WF100DPZ courtyards, used a project header footprint with shared courtyard edges on 2.54 mm centres and retained the nine individual assembly references. Verify actual header body tolerances. Adjusted zone thermal geometry to 0.28 mm gap and 0.36 mm spoke width. Selected GND pads on J1, J7, J12, J27, J39 and U38 use solid connections. Check solderability. Removed dangling copper and cleared silk from pads.
- KiCad 10.0.6 gives zero DRC errors, zero unconnected pads, zero parity mismatches and 106 silkscreen overlap warnings. ERC gives four warnings and no errors. Compared with e167e00, 1,609 existing netlist pin assignments are unchanged and only the 12 capacitor pins were added. Power symbol references were renumbered by generation.
- **Manufacturing hold.** The original and revised boards both have 161 unique via centres inside same-net SMD pad shapes, including L1. The geometric screen in `inspect/repair1/via-pad.csv` includes masked or intentional features and does not check partial intersections. Confirm exposed pads against paste and mask layers and obtain fabricator approval for the via fill and cap process or move affected vias. See [JLCPCB via covering](https://jlcpcb.com/help/article/pcb-via-covering).
- Review exports in `inspect/repair1/final-review/` have 442 matching BOM and placement references. Check the physical assembly preview, including the zero rotation offset assumed for the new nonpolar 0402 capacitors. The original `production/` is stale. Reports are `inspect/repair1/final-drc.txt` and `final-erc.txt`.
- Next electrical work includes charger switching and bootstrap paths, battery protection and load verification, USB pairs and crystal, regulator layout and Dynamixel startup. Preserve the existing CC1 switch behavior unless the owner changes the requirement. No bench tests have been performed. The schematic generator includes the component changes. A full board generation or autorouter run can overwrite the local layout and zone work.

## Assignment

Repair the remaining review findings in the KiCad 10 project in this directory. Preserve the dual ESP32-C5 architecture, 3S charger and protection, sensor and actuator interfaces, mechanical fit and reproducible generation workflow. Work from the current root project. Treat the existing production files as a previous snapshot. Hold manufacturing until the electrical and layout findings are resolved and verified.

**Concurrent work — AS5600 is owned by another LLM.** The user confirmed this. Leave that fix to its owner. At handoff, uncommitted changes in `gen/design.py` already moved U43 to U30 channel 7 and added R155/R156. The reviewed schematic and PCB still had the older wiring. Recheck live files before editing. While that work is active, use a separate working copy for overlapping edits or limit work to independent analysis. Coordinate before writing shared files, regenerating or merging. Never reset, overwrite or silently discard the other instance's work. A clean checkout alone may omit it.

## Establish the baseline

- Reviewed on 2026-12-19 with HEAD at `9d6420b` and local changes. Record the current HEAD, status and diffs. Preserve untracked work including `inspect/` and `production/`. Use `OfficeDeskSetup.kicad_pro`, the root schematic and PCB, and all eight subsheets. Files in `inspect/` are experiments.
- Read `SCHEMATIC_NOTES.md`, `ROUTING_HANDOFF.md` and the adjacent specification if available. Their historical board dimensions, routing status, addresses and reference designators may be stale. Reconcile against current files.
- Inspect `gen/design.py`, `gen/schgen.py`, `gen/make.py`, `gen/pcbgen.py`, `gen/route.py`, `gen/handvias.json` and `gen/jlc.py`. Preserve reference numbers, UUIDs, footprint edits and existing successful routes. Check for manual edits before regenerating. Test generation in a copy and compare the netlist and layout. A full route run can replace all tracks. Encode critical placement and routing constraints in the pipeline where practical, and protect any hand-routed sections from subsequent runs.

Run these commands from the project directory in PowerShell before and after repairs. Use a fresh output directory for each run. Inspect the reports even on a successful command exit.

```powershell
$k = 'C:\Program Files\KiCad\10.0\bin\kicad-cli.exe'
$out = Join-Path (Get-Location) ('inspect/review-' + (Get-Date -Format yyyyMMdd-HHmmss))
New-Item -ItemType Directory -Path $out
& $k version
& $k sch export netlist --format kicadxml -o "$out/net.xml" OfficeDeskSetup.kicad_sch
& $k sch erc -o "$out/erc.txt" OfficeDeskSetup.kicad_sch
& $k pcb drc --schematic-parity --refill-zones -o "$out/drc.txt" OfficeDeskSetup.kicad_pcb
```

Previous refilled run had **0 unconnected pads, 0 schematic parity issues, 33 DRC errors, 182 DRC warnings, 0 ERC errors and 4 ERC warnings**. Counts can vary with zone fills and concurrent edits. Compare individual findings. Connectivity checks cannot establish switching stability, safe battery operation or USB signal integrity.

## P0 — Charger and battery

1. **U6 BQ25792RQMR, L1, C10–C25 on battery.kicad_sch.** Check actual pin mapping against the [TI BQ25792 datasheet, tables 7-1 and PROG settings, sections 12.1–12.2](https://www.ti.com/lit/ds/symlink/bq25792.pdf). The symbol originated from BQ25798. R7 at 13.7 kΩ agrees with 3S, 750 kHz and default 12.6 V / 1 A. Confirm the intended pack accepts those defaults before firmware runs.
2. **Restore input bypass capacitance.** CHG_VBUS has C13 4.7 µF + C14 100 nF. TI recommends 2 × 10 µF + 100 nF. CHG_PMID has C15/C16 2 × 10 µF + C17 100 nF. TI recommends 3 × 10 µF + 100 nF. Select rated parts with verified DC bias curves, footprints and assembly codes. Check SYS (3 × 22 µF plus C22 and C32) and BAT against effective capacitance requirements. Preserve stable references when adding parts. Check USB inrush and source limits with the input FETs and both ports.
3. **Rebuild the local power layout first.** Original placement file gives approximate U6 centre distances of 14.1 mm to C14, 15.6 mm to C17 and 8.5 mm to C22. Original summed track lengths in mm were CHG_SW1 30.2, CHG_SW2 48.2, CHG_PMID 51.2, CHG_VBUS 69.3 and CHG_SYS 148.4. These include branches and exclude via depth. Measure actual pad-to-pad current paths and return loops before deciding what to move. Prioritize C22 and C17 then C14 immediately by their pins with short top-layer ground returns per TI. Cluster L1, bootstrap caps, REGN and bulk caps. Minimize switch-node area, maintain adequate copper and vias, and keep BATP and feedback away from switching copper. Check the dangling CHG_SW2 segment near (86.19, 50.17) mm. Document before/after geometry against TI's example.
4. **Independent battery review still required.** Verify U7 BQ7791501 variant thresholds, cell taps, balancing, shunt/Kelvin routing, Q1–Q6 polarity and gate limits, fuse, NTC placement and faults. Check charger enable, input current at startup and after watchdog resets, USB-PD negotiation and PROG port current limits. Verify 12 V priority, reverse blocking, undervoltage and transitions between sources. Calculate simultaneous load, stall current, copper/via heating and connector margins. Record assumptions about cells, copper thickness and loads. Escalate unresolved ratings to the user before release.

## P1 — Regulators, USB and board integrity

- **U11/U12/U13 on rails.kicad_sch.** Original summed lengths in mm were SW_3V3 43.8, SW_5V 27.9, SW_SERVO 39.7, BSV_FB 40.6 and BSV_COMP 31.5. Compare to the TPS54331 and AP63205 reference layouts. Cluster each converter with its local input bypass, diode where applicable, inductor and output caps. Keep high-current loops compact, sense the quiet output and isolate compensation and feedback from switch nodes. Review analog ground returns and plane cuts.
- **J2 → U4 → U5 → U15/U17.** Original D−/D+ trace totals in mm were USB_UP 108.7/111.5, USB_MAIN 57.0/48.2 and USB_IO 135.2/140.6. USB_IO_DM was entirely front copper while USB_IO_DP used front, back and In1. Inspect actual coupling and reference transitions. Route as pairs over continuous reference copper, use the fabricator's stack-up for differential impedance, minimize layer changes and provide return paths. Prioritize coupling over artificial length tuning. Move Y1 closer to U5 if possible (HUB_XI/XO totals 15.8/30.2 mm). These are signal-integrity risks, with no measured USB failure.
- **Thermals.** Resolve 11 starved GND reliefs at J1, J7, J12, J16, J27, J28, J37, J42, SW9, SW10 and U38. Check spoke count, isolated islands and current return across all layers. Refill and inspect again. Coordinate changes near J42 with the sensor owner.
- **Cleanup.** Inspect 30 dangling tracks and 2 dangling vias individually before removing copper. Repair 16 malformed courtyard reports on U32–U34 in the shared WF100DPZ footprint and update board instances. Check U31 too. Six overlaps involve J22–J24, J25–J27 and J34–J36. Preserve 2.54 mm mating geometry and verify actual bodies. Fix 128 silk overlaps and 22 silk-over-copper warnings while retaining polarity, connector and pin labels.
- **ERC.** Check U40 pins 1/2 (SDO/SA0 and SDX grounded) and U46/U47 pin 17 (exposed pads grounded) against actual part documentation. Correct symbol types where justified. Avoid global rule changes or blanket exclusions.

## Decisions and integration checks

- **AS5600, verify after the other instance finishes.** Original U43 on the upstream bus conflicted with either J42 sensor at fixed address 0x36. Confirm U30 pin 19 SD7 → U43 pin 6 SDA and U30 pin 20 SC7 → U43 pin 7 SCL, with R155/R156 4.7 kΩ to 3.3 V. Verify across sheets in exported XML, board, BOM and placement. Keep J42 on channels 5/6. Firmware must select only one of channels 5, 6, 7 at a time on U30 (0x71). Check documentation and firmware mappings. [AS5600 datasheet](https://www.mouser.com/datasheet/2/744/AS5600_DS000365_5_00-2488176.pdf#page=18) and [TCA9548A](https://www.ti.com/product/TCA9548A).
- **SW2/JP4.** Switching only CC1 intentionally makes charging with power off dependent on plug orientation. Preserve this unless the user chooses orientation-independent charging. Document the JP4 bypass and verify both orientations with power on and off.
- **Dynamixel.** U17 GPIO11/U0TXD drives U21 active-low enable with R70 pull-up. Verify whether ROM boot traffic enables the driver during startup. Check actual reset configuration and scope DIR, TX and bus before remapping or adding gating. Record any firmware changes.

## Completion criteria

Return the changed files, a concise change log, before/after reports and measurements, and a list of unresolved decisions. Aim for zero ERC and DRC errors, zero unrouted pads and zero parity discrepancies. Explain any remaining warnings or exceptions individually or by identical cause. Recheck mounting, antenna keepouts, sensor access and connector fit. Verify that generation preserves the fixes. After integration, regenerate and compare BOM, placement, Gerbers and drills in a fresh directory, including DNP status, orientation and newly added parts. Keep the old production snapshot separate.

Distinguish verified CAD results from pending bench tests. Plan current-limited bring-up with suitable battery simulation and instrumentation before using a live pack. Include rail startup/ripple, load steps, thermal behavior, charge and protection behavior, USB enumeration on both MCUs, individual AS5600 reads and Dynamixel reset behavior. Do not claim hardware validation from CAD checks alone.
