# MANTRA - Method of Characteristics, Aerothermo-Nozzle & Thermal Regenerative Analysis

Design a regeneratively cooled liquid rocket thrust chamber in one tool: the nozzle contour with the Method of Characteristics, and the
wall temperatures, heat fluxes, coolant state and wall stresses along that contour with a 2D thermal model of the cooling channels.
It runs as a desktop app (PySide6), from the command line, or as a Python library.

It combines two earlier tools:

* [Method-Of-Characteristics-Nozzle-Solver](https://github.com/AdmiralOctavio/Method-Of-Characteristics-Nozzle-Solver) (Flavio Cicero):
  2D MoC nozzle after NASA TM X-1502, chamber sizing with L*, thrust and perfect expansion sizing. Documentation in
  [docs/nozzle_solver.md](docs/nozzle_solver.md).
* [Rocket-Engine-Thermal-Simulator](https://github.com/AdmiralOctavio/Rocket-Engine-Thermal-Simulator), based on PyRocket (Jonathan
  Neeser): 2D finite volume sections of the chamber wall along the contour, hot gas and coolant correlations, nucleate boiling and
  critical heat flux, film cooling, helical channels, a wall stress screening, a creep rupture screening and a thermal ratcheting / cyclic
  life check (elastic core stress after O'Donnell-Porowski and ligament thinning after Porowski et al., NASA CR-168261). Documentation of the models in
  [docs/thermal_model.md](docs/thermal_model.md).

AI Usage Note: Throughout the development of this project, LLMs (Claude) have been utilised for specific tasks and improvements. However, the fundamental models behind this tool have not been generated or developed by such LLMs o.e. The following is what Claude has been utilised for this project thusfar: Creation of GUI/UI, research regarding L-PBF material properties (verified manually), research regarding nucleate and post-nucleate boiling models, .STEP CAD file generation. 

![Chamber and nozzle](docs/images/chamber.png)

## Installation

Python 3.10 or newer. All dependencies come as wheels from pip, so no FORTRAN compiler and no separate gmsh installation are needed.

```bash
pip install "thrust-chamber-designer[gui] @ git+https://github.com/AdmiralOctavio/MANTRA"
```

or from a clone of this repository:

```bash
pip install -e ".[gui,dev]"
```

On Linux, gmsh and Qt need a few system libraries, e.g. on Ubuntu
`sudo apt install libglu1-mesa libxcursor1 libxinerama1 libxft2 libegl1 libxkbcommon0`.

A Windows build that needs no Python is made by the CI workflow (see Packaging below).

## Use

### Desktop app

```bash
thrust-chamber-designer            # or: python -m thrust_chamber_designer.gui
```

The tabs follow the order of the work:

1. **Engine**: propellants, operating point and injector film. The chart shows the ideal Isp over O/F for the propellants, with the chosen O/F
   and the stoichiometric O/F.
2. **Chamber & Nozzle**: chamber shape (contraction ratio, slope, radii, L* or length) and nozzle settings. *Solve nozzle* (F5)
   sizes the throat and the nozzle for the thrust and perfect expansion, and shows the contour with the characteristics, the
   performance and the mass flows. *Export contour* writes `params.csv`, `Contour.csv`, `Contour.dxf` and an STL.
3. **Cooling**: coolant, film cooling, cooling channels and wall material, with the firing time and number of firings for the creep
   rupture screening and the cyclic life. Channel height, fill factor, inner wall thickness and
   helix angle can be constant or given as points along the chamber. The preview shows a piece of the jacket in 3D, cut at a
   section that the slider moves along the chamber (at the throat to start with), with the wall half transparent so the channels
   show and their sizes written on the cut; next to it the whole chamber with the coolant in its channels, which shows the number
   of channels, their splits and the helix; and under them the channel sizes along the contour against the smallest printable
   channel. Drag a picture to turn it, double click to put it back. *Export 3D model (STEP)* writes `Cooling_Jacket.step` for CAD
   (Fusion 360, CATIA / 3DEXPERIENCE, SolidWorks): an assembly of named, coloured parts, either inner wall, outer wall, ribs and
   coolant channels, or the jacket as one solid and the coolant channels. Ribs and channels are one part each, with a body per rib
   or channel; the channel bodies are the coolant volume, for cutting, CFD or a look at the channels. The channel corners are
   rounded by the corner fillet, which is not part of the thermal model. The channels are open at both ends for manifolds to be
   added in CAD. The separate parts touch to within 1e-5 mm but are not built from shared faces, so a boolean union of them can
   fail: export the jacket as one solid when you need it whole.
4. **Thermal**: models and solver settings. *Step at the throat* puts the sections closer together within the *fine zone* around
   the throat, where the heat flux peaks, and lets the step grow smoothly (by 1.2 times per section) to the step along the contour
   away from it: the throat is resolved finely without solving the whole chamber at that step. *Run thermal simulation* (F6) runs
   in a separate process: the window stays usable, the wall and coolant temperatures appear as the sections are solved, and
   *Cancel* stops it at any time.
5. **Results**: summary and warnings, the plots of PyRocket (temperatures, heat flux, critical heat flux, heat transfer
   coefficients, coolant pressure, Reynolds number, wall temperature differences, stresses, Bree diagram, creep, cyclic life), the temperature field of
   every section, and the 3D view of the joined sections.
6. **Throttle**: thermal limits over the throttle range. *Run throttle analysis* (F7) solves every chamber pressure with every core O/F on
   the contour of the nozzle, with the film as modelled and, if *Also solve without credit for the film* is ticked, without credit for it. The map fills up as the points are solved, and at the end the O/F
   schedules read off it are solved on the mesh of the Thermal tab and listed with their limits and notes. *Graphs* chooses the heatmaps of
   the map (wall and coolant limits, Isp, thrust, mass flow, c*, stresses, life, injector stiffness and more). *Cancel* stops it at any time,
   and *Open results* shows an earlier run again. See *Throttling* in [docs/thermal_model.md](docs/thermal_model.md).

Designs are saved as JSON files (File menu). *View* switches between a light, a dark, an Aero theme (Vista / 7, Frutiger Aero) and
an LCARS theme (the consoles of a 24th century starship: black, with elbows and bars of orange, peach and lilac around the window, a
column of buttons for the tabs, pill buttons and condensed capitals; the status shows in the bottom elbow). The plots and the 3D view
follow the theme. In the Aero and LCARS themes on Windows 11 the title bar and window border take the colours of the theme as well.
The LCARS theme takes the Antonio font when it is installed (Google Fonts), else Bahnschrift, which comes with Windows 10 and 11.
The LCARS theme also chirps when a button, tab, field or menu is used, hails when the nozzle is solved or a thermal run or throttle
analysis is done, and sounds an alarm with a warning or error box (the console warning for a question such as unsaved changes, the
damage alarm for a failed run, the red alert for a critical error) in place of the sounds of Windows; View > LCARS sounds turns
them off.

![Thermal run, Aero theme](docs/images/thermal_aero.png)

![3D view of the sections, Aero theme](docs/images/sections_3d_aero.png)

![Chamber and nozzle, LCARS theme](docs/images/chamber_lcars.png)

### Command line

```bash
tcd new my_engine.json                    # design file with the default inputs
tcd nozzle my_engine.json -o results      # nozzle only
tcd nozzle my_engine.json --step          # also Cooling_Jacket.step: inner wall, outer wall, ribs and channels for CAD
tcd nozzle my_engine.json --step jacket   # the same with the jacket as one solid
tcd run my_engine.json -o results         # nozzle and thermal simulation, all files and plots in results/
tcd throttle my_engine.json -o results    # map of throttle level against O/F, and the O/F schedules read off it
```

`tcd throttle` solves every chamber pressure with every core O/F on the fixed contour, with the film as modelled and, with `no_film_credit`
in the `throttle` block, without credit for it, and writes `throttle_map.csv`, `throttle_map_film.png` (and `throttle_map_no_film.png`) and, for the schedules on the mesh of the design,
`throttle_schedule.csv`. It takes several minutes, `-j` sets the number of points solved at the same time and `--no-verify` stops after the
map. The ranges, limits and an optional schedule of your own are in the `throttle` block of the design file, see
[docs/thermal_model.md](docs/thermal_model.md).

### Python

```python
from thrust_chamber_designer.core.design import Design
from thrust_chamber_designer import pipeline

design = Design.load("examples/600N_N2O_ethanol80.json")
nozzle = pipeline.design_nozzle(design)            # contour, performance, mass flows
setup = pipeline.build_thermal(nozzle, "results")  # thermal model on the contour
sim = pipeline.run_thermal(setup)                  # writes results/sim_data.csv and section_fields.npz
```

## How the two models are coupled

* **One chemistry source.** NASA CEA through the `cea` package for everything: the nozzle (chamber temperature, c*, gamma and molar
  mass at the throat, gamma at the exit) and the thermal model (transport properties). rocketcea is not used any more. For the default
  case of the nozzle solver, the throat gamma of the two differs by 2e-5.
* **Expansion ratio.** The exit gamma depends on the expansion ratio, which is only known from the contour. CEA and the nozzle
  sizing are repeated until CEA runs at the expansion ratio of the contour (3 to 4 times). The nozzle solver used a fixed 5.77.
* **Mass budget with film cooling.** The O/F of the design is the core (combustion) O/F, at which CEA runs. Film coolant is extra
  fuel from the same feed:

  ```
  fuel feed = core fuel + film,    film = film fraction x fuel feed
  feed O/F  = core O/F x (1 - film fraction)
  ```

  The throat is sized for everything that goes through it (oxidiser + fuel feed) with the c* of the core, and the cooling channels
  carry the fuel feed (or a set fraction of it). With this sizing the film fraction does not change the nozzle at all, only the
  split of the mass flow: it can be chosen after the nozzle, and the mass flows on the Chamber & Nozzle tab follow it without
  solving again. The injector film is set on the Engine tab next to the core O/F, rings of ports in the wall on the Cooling tab.
  The film is counted as if it gave the exit velocity of the core; its real loss of performance is left to the c* efficiency.
* **One c\* efficiency** for the nozzle sizing and the thermal model.
* **Contour.** The thermal model takes the contour of the nozzle directly, no CSV file. The resampling along the contour puts a
  section exactly at the throat (on PyRocket's example contour the old resampling made the throat area 2.3 % too large).

Together these change the default case of the nozzle solver by little: mass flow -0.26 %, throat radius -0.13 %, expansion
ratio 5.05 to 5.09.

## Note on the critical heat flux

From the use of the thermal model for DLX-1000A, a regeneratively cooled N2O / ethanol engine: the model predicted the critical heat
flux to be exceeded by a factor of about 2.5 to 3 around the throat and in the nozzle, yet the engine survived 2 s and 3 s test
burns. Exceeding the CHF would lead to failure within about 0.1 s, so either the CHF is underestimated a lot, or it is not what
decides failure here. Keep this in mind when judging the CHF results of your own engine (see also the post-CHF options in
[docs/thermal_model.md](docs/thermal_model.md)).

## Tests

```bash
pytest            # about 3 minutes; pytest -m "not slow" skips the thermal runs
```

The regression tests compare against results of the original code: the nozzle solver reproduces the contour, mass flow and thrust
of the original solver to 1e-9 (with the same combustion properties), and PyRocket's example case matches its original
`sim_data.csv` to 1e-6.

## Packaging

`packaging/thrust_chamber_designer.spec` builds a folder with an executable with PyInstaller:

```bash
pip install ".[gui]" pyinstaller
pyinstaller --noconfirm packaging/thrust_chamber_designer.spec
dist/ThrustChamberDesigner/ThrustChamberDesigner --self-test some_folder    # nozzle and a coarse thermal run, exit code 0 if it works
```

The GitHub Actions workflow runs the tests on Linux and builds the Windows app, runs its self test and uploads it as an artifact
(Actions tab, *ThrustChamberDesigner-windows*). The packaged app leaves out QtWebEngine (about 400 MB), so the 3D view opens in the
web browser there.

## License

GNU General Public License v3, like both tools it is based on.
