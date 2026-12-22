# tools/

## sh/

`sh_consumer_machine.py` is a small, fail-closed SuperH integer interpreter
(no devices or interrupts), written from the Renesas manual. Use it to run
one firmware routine on chosen inputs, e.g. to check how the firmware decodes
a field. Load the decoded image from `ntg1.firmware.decode_package(...)` at
`0x0C002000`. `rea_machine_acceleration.py` adds optional instruction
indexes. Tests: `cd tools/sh && python3 -m unittest test_sh_consumer_machine`.

`sh3emu.c` is the fast one: the whole CPU in C with privileged state, interrupts, the
timer unit, the analog converter, DMA, the flash chip and serial output (about 200 million
instructions a second, against half a million in Python), meant to start the application
image itself. `sh3emu_ata.c` (included by it) is the DVD drive behind the box's FPGA: an
ATAPI drive that serves an ISO file. `sh3emu_most.c` is the MOST network transceiver
(OS8104) as far as the software's network layer needs it, with its control messages in
both directions and its interrupt. Build and run:
`cc -O2 -o tools/sh/sh3emu tools/sh/sh3emu.c`, then

    tools/sh/sh3emu B00306710.XBD.decoded.bin --max 3000000000 --dvd DISC.iso \
        --flash a0000000=flash.bin --most-on --patch 0c128c70=afc7 \
        --patch 0c2296ba=e064 --patch 0c2296bc=7064 --patch 0c2296be=7064 \
        --patch 0c2296c0=000b --patch 0c2296c2=0009

It prints the serial output (the software's own trace, one line per console channel),
every command the software sends to the drive, every message it sends on the MOST
network, and at the stop the simulated time, the registers, the last branches and every
device register the software touched.
`--flash` puts a file into the flash before the start. For the first run that is the
application package as it is on the disc (`python3 -m ntg1 extract ISO B00306710.XBD
FILE`) at A0030000, with `--flash-out flash.bin`: the software then installs the second
package itself, and the kept `flash.bin` goes to A0000000 in later runs.
`--most-on` lights the MOST ring (a timing master is assumed); without it the software
shuts the box down after about 20 seconds, as a real one does when the car's network
sleeps. The `--patch` words are for the V19 software only: the first keeps the console
talking after its first 10 seconds, the other five answer the database manager's
question for the GPS receiver's software version with 300 ("no update wanted"), because
the receiver itself is not modelled.

State of 13 Dec 2026: the V19 image boots VxWorks and starts the whole navigation
application; its own driver finds the drive and the disc manager mounts the disc and
opens its files. The database manager compares the software packages on the disc with
the flash (on an empty flash it waits for a confirmation, with the application package
in place it installs the second package by itself, 551,868 bytes to A0350000), goes
through the resource, speech and GPS software stages, opens the map database
(`ED722.xah`), loads the ten `.tlt` tables and enters its main loop; the map task opens
the map file and loads its first blocks, and the software reports "fully operable"
(V19 after 24 simulated seconds, a region-subset OSM build after 14). The network layer
reaches "network on" and announces the box's functions to the network master. The
original V19 image and a region-subset OSM build go through the same stages, neither
with an error message. From there the software waits for the head unit.

On Windows `msvc\build.bat` builds the library for `navbox.py` with MSVC. `NavBox.twin()` makes a
copy of a started box, for many questions from one start where there is no `fork`.

`navbox.py` plays the head unit. It runs the same interpreter as a library, hands the
software MOST control messages (they arrive through the transceiver's receive buffer and
its interrupt, IRL level 9 behind the FPGA) and collects and decodes what the software
sends. The software answers a node at address 0100 without any network master
registration. Its navigation function block (52, instance 0) lists 175 functions; the
ones used here, with parameter formats read from the V19 software:

- destination entry: 251 selection criteria, 254 value list, 456 value detail. A place
  is a "location description": a count and (criterion, type, text) elements; criterion 1
  is the country, 2 the town, 124 the position as text in units of 360/2^32 degrees.
  With these the software lists the disc's countries and towns and returns a town's
  full description.
- 260 new trip: destinations as location descriptions, and a place to start from.
- 274 start guidance, with the route handle the new trip returned.

One command asks for a route between two towns:

    python3 tools/sh/navbox.py B00306710.XBD.decoded.bin --dvd DISC.iso --flash flash.bin \
        --route CZ/BRNO CZ/PRAHA --quiet

It looks both towns up through the software's destination entry, hands over the trip
with the first town's centre as the place to start from, starts guidance, and prints the
routes the software's guidance task reports on its console: length, number of road links
and the software's own checksum over the links. About two minutes of computer time; the
software reports a first route about 50 simulated seconds after the request and a
second, with more links, about 35 seconds later (its guidance loop runs every 16
seconds when no position updates arrive). The same request gives the same checksum
every time.

State of 13 Dec 2026, head unit side: on the original V19 disc the software calculates
Brno to Praha as 206.0 km over 1,275 links (first report 205.9 km, 359 links) and the
way back as 206.5 km, loads the road data between the towns on its own, names the first
streets and works out the first manoeuvres. A region-subset OSM build (Czechia)
calculates the same requests (207.1 km and 207.8 km) and short routes.

Compared with the car test of that OSM build (docs/HARDWARE-TESTS.md, "v6 in the car"),
asked from the town the car stood in:

- The route to Brno that left the motorway shows here too: 317.7 km on the OSM build
  against 233.0 km on V19 for the same request (the software's search log ends in
  another mode and takes twice as long), and road by road it is the route photographed
  in the car: through Praha's tunnels to the D4, minor roads to Votice, south to Tábor,
  east past Pacov, back on the D1 near Humpolec. So route choice can be compared
  between discs at the desk, with the software's own search.
- The resets during the first short route calculations do not show: the same short
  route is calculated (2.06 km on both discs). Whatever resets the box in the car is
  outside what runs here.

Differences to the car that may matter: no GPS receiver (the start is a town centre
handed over with the trip, the five patch words stand in for the receiver's version
answer), no head unit asking for the map picture (nothing is drawn, so the map task's
route line work is not exercised), a flash image without the car's stored destinations
and learned data, and only one way of asking (towns, not streets or house numbers).

The route's roads. `--links FILE` adds the routes with their road links to the route
command's output, as JSON. The software keeps a route as a list of link numbers
(block number on the disc * 65536 + offset of the link's entry in its block, + 1 when
driven from the link's first node to its second); `navbox.py` reads the list from the
software's own route record when the route is reported, and checks it against the
checksum on the console. `ntg1/route_links.py` finds the numbers in the level-1 tiles
of the same disc: every link of a finished route is found, and each starts where the
one before ends. Then

    python3 -m ntg1 route DISC.iso FILE [OUT.geojson] [--against DISC2.iso FILE2]

prints the route as stretches by street name (links without a name by road class),
writes its line as GeoJSON, and with `--against` lists where the two routes run more
than 250 m apart for at least 1 km, with coordinates and street names: link numbers of
two discs cannot be compared, lines on the ground can. The viewer draws a route file
over the map of the disc it was calculated on ("Show route", viewer/README.md).

Routes from the viewer. `navbox.py IMAGE --dvd DISC.iso --package PACKAGE --serve DIR`
starts the box once and then calculates a route for every request line on its standard
input (`{"id": 1, "start": {"town": ["CZ", "BRNO"]}, "destination": {"lon": 14.43,
"lat": 50.081}}`) in a forked copy of the started box, four at a time; DIR/1.json holds
the request's state and, once done, the routes with their links. `--package` is the
application package as it is on the disc (`B00306710.XBD`), put into an empty flash: the
software installs its second package itself while it starts, as in the car, and then
gives the same routes as with a kept flash image (a 233 km V19 route: same length, same
checksum). A point alone (criterion 124) is taken as a start or a destination: the software
starts on the nearest road and refuses the trip (route handle 0) when it finds none; a
town the disc does not have comes back without a position. The drive model reads the ISO
with `pread`, so the forked copies do not disturb each other's reads. The viewer's route
planner runs all this (viewer/README.md, "Route planner").

Destination entry. The head unit's menus ask function block 52 with a location
description (the choices so far; the last element is the one being entered, its text so
far): 251 SelectionCriteria (what can follow: 1 country, 2 town, 6 postcode, 0x10 town
part, 3 street, 4 crossing, 5 house number, 0x4FF/0x500 points of interest), 255 ValueSpell
(the text filled in as far as it is unique, the letters that can follow, whether it is a
whole name), 253 ValueCountGet (+ u32 limit), 254 ValueListGet (+ u32 limit, two option
bytes; at most 20 names from the text on, alphabetically) and 456 ValueDetailGet (the
place: 124 position, 121 the software's reference; a house number gives its range, e.g.
`2..18`, and a position the software works out, sent as two 32-bit numbers, type 0x12).
A country is named by its code (`CZ`) or as the list names it (in the software's language,
`TSCHECHIEN`). A NewTrip to a house number calculates as to a town. Each question takes
0.1 to 0.7 s; with `--serve`, `{"id": .., "ask": "spell", "entry": [[1, "CZ"], [2, "BR"]]}`
is answered in a copy of its own beside running routes (`NavBox.entry`). The viewer's head
unit app (`/unit`) runs it.

Tests (need a C compiler, no firmware): `cd tools/sh && python3 -m unittest test_sh3emu`;
they compare the CPU instruction by instruction with `sh_consumer_machine.py`, drive
the flash chip, the DVD drive (on a made-up disc image) and the MOST transceiver
register by register, including a received message and its interrupt, and check how
`navbox.py` packs messages and location descriptions.

`shdis.py` is a reading aid: `dis ADDR:COUNT` prints disassembly with
literal-pool values, strings and call targets resolved, `funcs LO HI` lists
the functions in a range with their calls and strings (labels from
`names.json`). For anything authoritative prefer REA → Rizin (see
docs/ROADMAP.md, "Working rules").

## snap_check.py

Read only: what the routing tiles of an image hold around one position (the
cell's tile, nearby links with names, attribute word and connected part, the
same on the original, and the OSM highways there with their tags and free
ends). Written for the car-test faults in [docs/SNAPPING.md](../docs/SNAPPING.md).
`PYTHONPATH=. python3 tools/snap_check.py ISO LON LAT [--original ISO] [--osm PBF]`.
