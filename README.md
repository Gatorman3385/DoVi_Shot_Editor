# DoVi Shot Editor

A Windows GUI for Dolby's CM tools (`cm_analyze` and `cm_offline`).

Generate Dolby Vision metadata from an HDR10 ProRes, or open an existing XML or
RPU, and edit it shot by shot: fix the cuts, set the blanking (variable L5),
analyse, and trim (L8).

Starting from an HDR10 video alone, the cuts are found with madVR and need
checking.

Early build, questions and feedback are welcome in the
[Doom9 thread](https://forum.doom9.org/showthread.php?t=187270). It runs as a local
page in your browser, served by Python on 127.0.0.1 only. Nothing is installed
or sent anywhere. No Dolby software is included; it calls Dolby's tools where
you have them.

This is an unofficial project, not made or endorsed by Dolby. Dolby and Dolby
Vision are trademarks of Dolby Laboratories. Dolby's tools have to be downloaded
from Dolby, under their own terms.

## Requirements

- Windows and a browser, Edge or Chrome for HDR.
- Python 3.14 on the PATH, no extra packages. Other versions may work, but are
  not tested.
- Dolby's tools in one folder: `cm_offline.exe` (picture), `cm_analyze.exe`
  (Analyse), `metafier.exe` (checks on Export, and opens a 5.1.0 XML or an
  RPU).
- `dovi_tool.exe` for the RPU on Export, and `dovi_meta.exe` to open an RPU, in
  that folder or on the PATH.
- `ffmpeg.exe`, in that folder, on the PATH, or chosen in **Settings**.
- For a video with no Dolby Vision XML only: madVR (installed with its
  `install.bat`) and LAV Filters. `madvr\madMeasureHDR.exe` in the tools folder
  is found by itself, else choose it in **Settings**.
- No NVIDIA card needed: Dolby's tools use CUDA when they find it, else the CPU
  (**Settings**, **CPU only**, forces the CPU). Analysis is slower on the CPU,
  with the same results.

## Getting the tools

- Python: [python.org](https://www.python.org/downloads/).
- Dolby's tools: from
  [Dolby](https://customer.dolby.com/content-creation-and-delivery/dolby-vision-professional-tools-v564),
  free, with a Dolby account.
- dovi_tool: [releases](https://github.com/quietvoid/dovi_tool/releases), the
  `x86_64-pc-windows-msvc` zip.
- dovi_meta: [releases](https://github.com/saindriches/dovi_meta/releases), the
  `x86_64-pc-windows-msvc` zip.
- ffmpeg: [Windows builds](https://ffmpeg.org/download.html#build-windows).
- madVR (video with no XML only):
  [madVR_113b.zip](https://github.com/Gatorman3385/DoVi_Shot_Editor/releases/download/v0.0.6/madVR_113b.zip).
  Put the `madvr` folder in the tools folder and run its `install.bat` with
  admin rights.
- LAV Filters (video with no XML only):
  [releases](https://github.com/Nevcairiel/LAVFilters/releases), the installer.

## Start

Download the latest zip from **Releases** on this page, and unpack it anywhere.

Run `Editor.bat`, or drop an XML (or RPU), a ProRes or both on it. The first
time, set the Dolby tools folder in **Settings**. With matching names
(`Film.xml` + `Film.mov`) one file is enough. While the editor is running, drop
new files on `Editor.bat` to open them in it. Start-up errors show in a message
box.

Three lines at the top of `Editor.bat` can be changed in Notepad. Keep them when
you update.

- `DVSHOT_PORT=8765`, the page's address, `http://127.0.0.1:8765/`. If another
  program is using it, the next free port is used (the next 19, then any) and
  written to `%LOCALAPPDATA%\dvshot\port`, so the next start finds it.
- `DVSHOT_QUIT_MINUTES=10`, quit by itself after this long with no tab open (0 =
  never). Unsaved edits keep it running, so opening the page again brings them
  back. To save them instead, tick **Auto-save project when idle** in
  **Settings** (off by default): it then saves the project (`Film.dvshot`, as
  **Save project** does; no XML or RPU) before it quits.
- `DVSHOT_STARTUP_LOG=0`, no log is written. Set it to 1 to keep start-up
  errors, port changes and quits in `%LOCALAPPDATA%\dvshot\launch.log`. The log
  may contain the names and folders of your films, so read it before you share
  it. It stays on your PC.

**Quit** (top right) stops it at once. **Settings** shows the address and how
long it waits before it quits by itself.

The page opens in your default browser. To use another one, choose it in
**Settings**, **Browser**: Edge, Chrome or any program. After **Save** it offers
to open the editor there at once, with your work as it is; the old tab then says
it can be closed.

## Workflow

1. **Open** the XML (or RPU) and video, or the video alone (see Inputs).
2. Fix cuts on the shot strip.
3. Set blanking per shot.
4. **Analyse** the shots that wait for it.
5. Trim.
6. **Export XML / RPU**.

**Save project** (Ctrl+S) at any point keeps the work without writing an XML.

A 4.0.2 shot can always be trimmed. It waits for Analyse only when its cuts or
its blanking change, and its trims still work while it waits (a reminder says
the picture under the trims changes on re-analysis). Shots from a 2.9 film or
from madVR cuts are locked until analysed.

## Inputs

- **4.0.2 XML (CM v4.0)**, from Resolve or `cm_analyze`. Opens as is.
- **5.1.0 XML (CM v4.0)**, from Resolve or `dovi_meta convert`. Opened as 4.0.2
  (made by `metafier`); Export writes 4.0.2. The file itself is not changed.
- **2.0.5 XML (CM v2.9)**, from `dovi_meta convert` of a disc RPU. Converted on
  opening, cuts kept. Every shot waits for Analyse and is locked until then: its
  trims can't be changed. Per-frame v2.9 values are dropped, and L1 is brought
  within the v4.0 limits as `dovi_tool` does.
- **HDR10 video with no XML.** **Open** offers **Find shots with madVR**. madVR
  measures the video and `cm_analyze` writes `<video>.xml` beside it for the
  mastering display you pick (taken from the video's HDR10 metadata when
  present). `<video>.measurements` is kept beside it and reused. The cuts are
  automatic and need checking: madVR can add cuts or miss some. Shots stay
  locked until analysed. A `.mov` is read through a temporary hard link named
  `..._transfer=hdr_matrix=2020.mov`; the video is never renamed. A video that
  already has Dolby Vision in it is refused here: open it together with its RPU
  or XML instead.
- **RPU** (`.bin` / `.rpu`, CM v4.0 or v2.9), always with its video (for the
  size and frame rate). `dovi_meta convert` writes `<rpu>.from_rpu.xml` beside
  it (v4.0 saved as 4.0.2 by `metafier`), and `dovi_tool export` gives the exact
  L5, so a shot with uneven bars keeps them. Each shot takes its first frame's
  L5; **Open** says how many shots change L5 inside. Made once, reused while the
  RPU is unchanged. `metafier` would refuse two things, so the editor repairs
  them and **Open** says so: shots with no L9 get the one the RPU has in its
  other shots, and an L9 that changes inside a shot becomes DCI-P3 for the whole
  film. Your RPU is not changed.
- **Video**: ProRes `.mov`, PQ BT.2020, same frame count and rate as the XML.
  Dolby's tools do not read `.mkv` or `.mp4`, nor HEVC, H.264 or DNxHR in a
  `.mov`, so those are refused; make a ProRes first.
- **Video cropped beforehand** (3840 x 1600 of a 3840 x 2160 film). **Open**
  asks what the export is for: the full frame with the bars put back, or the
  cropped picture with no bars. The bars come from the RPU when there is one,
  else they are split evenly; you can also type them. The page stays in the
  video's pixels. The answer is kept by **Save project** and **Export**;
  **Change** in the Blanking window asks again. Only for films with one shape:
  shots with more picture than the crop are counted in the question and need
  the uncropped video.
- **XML alone**, no video: everything but the picture, thumbnails and Analyse.
  Selecting a shot names it where the picture would be. The XML does not hold
  the frame size, so choose it in the Blanking window (3840 x 2160, 1920 x 1080,
  ... or **Other**) to set blanking and get the RPU on Export. **Export** and
  **Save project** keep it; a video opened later uses its own size.
- **Project** (`.dvshot`), written by **Save project**: the film exactly as it
  was left. It knows its own video.

Every film gets the 100, 600 and 1000-nit target displays: a missing 600 (ID 27)
or 1000 (ID 48) is added on opening, and Analyse writes their L2. **Open** says
when shots that do not wait for Analyse have no L2 for them yet.

## The page

- **Picture**: the shot mapped by `cm_offline` for the chosen target; the slider
  moves through the shot. Wheel over the picture, or click it and use Left /
  Right: one frame a step, 10 with Shift. Up / Down goes to the shot before /
  after, Home / End to the first / last frame. The picture is HDR, a lossless
  16-bit PQ PNG: with HDR on in Windows, Edge or Chrome shows it as HDR, the
  100-nit target at its 100 nits. Without HDR the HDR targets look flat and dim;
  tick **SDR** for the plain picture (it is remembered). Other browsers, such as
  Firefox, may not show it as HDR: the note under the picture says so. Untick **Tone mapping**
  (or press M) to see the frame straight from the video, with no mapping.
- **Trims**: Level 8 per shot and target with Resolve's names, plus Mid Tone
  Offset (L3). Tone Detail only touches fine detail, on the 100-nit target; even
  at -1 or 1 it is too small to see in the Picture window. Double-click a name
  to restore it, **Reset shot** restores the shot. Click a number box, then the
  wheel over it: 0.01 a notch, 0.001 with Shift. If the box isn't clicked, the
  wheel scrolls the page and changes nothing.
- **Shot strip**: **Add cut here**, **Remove cut**, **Merge picked shots**,
  **Start shot here** / **End shot here**, **Join shot with both neighbours**
  (useful when a flash was cut as a shot of its own). Picked means selected:
  Ctrl or Shift + click a thumbnail picks more than one, Ctrl+A picks every
  shot. After a click on a thumbnail, Up / Down go to the shot before / after.
  The shot table picks the same way: a click picks one shot, Shift + click adds
  the shots in between, Ctrl + click adds or takes away one. The strip scrolls
  only to bring a shot into view, and stays put after **Copy to picked** /
  **all**.
- **Analyse**: re-measures the waiting shots with `cm_analyze` at the chosen
  tuning (`cm_analyze`'s own setting), inside each shot's blanking. With none
  waiting it takes the picked shots, to analyse them again at another tuning.
  Trims made here stay; trims the shot came with in the file go, as in
  Resolve, since they were made on another analysis. **Analyse all**, or **Analyse** with every shot picked, does
  the whole film after asking; one Undo step. Each shot's detail shows the
  tuning it was analysed with in this session; the XML does not record it.
- **Blanking (L5)**: Top / Right / Bottom / Left in video pixels, as in Resolve;
  uneven is fine. Enter or the wheel over a clicked box (1 px, 10 with Shift)
  applies. **Copy to picked** or **Copy to all** shots; the reset icon returns
  to the film's shape. With no video, choose the frame size here first. Setting
  a shot back to the blanking it was analysed with clears its Analyse wait.
  **Check** shows the shot's frame straight from the video, full size, lifted
  (gamma 2.5, slider). Wheel zooms, drag moves, **Fit** / **1:1**. Choose an
  edge to zoom onto it; the arrow keys move it 1 px (10 with Shift), applied as
  the boxes do. Page Up / Down: frames.
- **Scopes**: Waveform, Waveform RGB, Parade, Vectorscope, Histogram. The scale
  is in nits, placed on the picture's own curve (PQ, or BT.1886 for the 100-nit
  target); untick **Nits** for 10-bit (0-1023). They measure an 8-bit picture.
- **Undo / Redo**: Ctrl+Z / Ctrl+Y, 100 steps. Not kept in a project.
- **Save project** (Ctrl+S): `Film.dvshot` beside the source, the film as it is
  (shots waiting for Analyse, exact edges, locks). No XML, no RPU, no checks.
  **Open** or **Recent** brings it back. **Quit** never saves it.
- **Export XML / RPU**: writes beside the source; your original file is never
  written. An opened `Film.edited.xml` is saved back to itself. Exporting from
  the original film replaces an earlier `Film.edited.xml` if there is one. It
  writes:
  - `Film.edited.xml`, checked with `metafier`. A shot whose trims changed
    here gets its L2 (the CM v2.9 trims) updated to match them by
    `metafier --update-cm29-metadata`, as Resolve does; other shots keep theirs;
  - `Film.edited.blanking.json`, what the XML cannot hold: each shot's exact
    edges, which shots wait for Analyse, the crop each was measured on.
    **Open** reads it back, only with the XML it was saved with;
  - `Film.edited.l5.json`, every shot's exact blanking as a `dovi_tool editor`
    file;
  - `Film.edited.bin`, profile 8.1: `dovi_tool generate` from the XML, then that
    L5 applied, then read back and compared frame by frame. Its L6 MaxCLL /
    MaxFALL are taken from the new RPU's own L1: the whole numbers of the "RPU
    content light level (L1)" line of `dovi_tool info -s`. The XML gets the same
    numbers. The RPU has L2 for 100, 600 and 1000 nits, your L8 trims, and the
    L11 of the RPU you opened. It also gets a blank 300-nit target (L8 and L10),
    which is not in the XML. Needs the frame size: the video's, or the one
    chosen with no video. If any step fails there is no RPU, never an old one.
  - `Film.edited.p7.bin`, only when a profile 7 RPU (FEL or MEL) was opened and
    is still beside the XML: that RPU with the new CM v4.0 levels (1, 2, 3, 5,
    6, 8, 9, 10) copied in by `dovi_tool editor`, so the enhancement layer
    stays. Its scene cuts are then set to the edited ones (the level copy keeps
    the old cuts). Checked: still profile 7, CM v4.0, same frames, cuts and L5
    equal to `Film.edited.bin`. L4 stays the original's, and so does L11.
  - Use `Film.edited.p7.bin` with the original disc video (it keeps the FEL or
    MEL layer), and `Film.edited.bin` with a single-layer HEVC video.
  - RPUs are written as `.bin`. A `Film.edited.rpu` or `Film.edited.p7.rpu`
    already there is removed on Export.

The windows can be hidden, resized, swapped, or dragged by the title to a free
place (**Drop here**). **Settings** has an interface size: **Automatic** draws
everything smaller, down to 75 %, when the browser window is under about 1900 x
950.

## When something goes wrong

Open an issue here on GitHub, or post in the [Doom9 thread](https://forum.doom9.org/showthread.php?t=187270),
and say which version (**Settings** shows it). A report helps:

1. Tick **Enable logging** in **Settings**, and **Save**. It is off until then,
   and nothing is gathered while it is off.
2. Do the thing that went wrong again.
3. **Settings**, **Save a report**: a text file, saved by the browser (normally
   to Downloads). File and folder names, your name and the PC's name are left out,
   but read it before you post it, issues and forum posts are public.

This log is not the start-up log above. It stays on this PC (about 2 MB at
most); **Delete the log** removes it.

## Known limits

- L5 that changes inside a shot is not kept: each shot takes the bars of its
  first frame.
- A FEL film is analysed as the picture given. Bake the BL and EL into a ProRes
  first for the full FEL picture, with
  [DoViBaker](https://github.com/erazortt/DoViBaker).
- The XML, RPU or project must be on this PC. The video can be read over the
  LAN.

## Blanking and analysis

Analyse measures only the picture inside the blanking, like Resolve's output
blanking: the shot is cropped to a temporary ProRes (422 HQ, q1) and analysed.
The pieces go in `%TEMP%\dvshot_analyse_*` (each deleted after use, the folder
removed at the end). The crop is mod 2: an odd left/right edge goes 1 px in, an
odd height loses a row on its odd side (276 / 275 becomes 276 / 276).

`cm_analyze --letterbox` is not used because it reads L1 max too high. The
cropped picture gives nearly the same values as Resolve at tunings 1 to 5.
Tuning 0 does not match Resolve's Legacy CM4 L1.

The XML holds only each shot's shape (L5 aspect ratio), so uneven edges come out
centered from it, and where a shot has side bars too, `dovi_meta` and
`dovi_tool` drop its top and bottom bars. The RPU gets the exact edges from
`Film.edited.l5.json` instead, and **Open** gets them back from
`Film.edited.blanking.json`.

## Thumbnails

Pictures are cached; thumbnails are kept on disk, in
`%LOCALAPPDATA%\dvshot\thumbs` unless **Settings** says otherwise (it shows
their size and can clear them). Thumbnails show each shot as the film was
opened: trims and Analyse show in the big picture, not in the thumbnails.

## Credits

- [DoVi_Scripts](https://github.com/R3S3t9999/DoVi_Scripts) by R3S3t9999,
  several methods here follow it.
- Dolby's CM tools, `cm_analyze`, `cm_offline` and `metafier`.
- `dovi_tool` by quietvoid, makes and edits the RPU.
- `dovi_meta` by saindriches, opens an RPU.
- madVR by madshi and LAV Filters by Nevcairiel, find the cuts in a video with
  no XML.
- FFmpeg.

Only madVR is offered here, unchanged and with its licence, as a separate
download.

## License

MIT, see `LICENSE`.
