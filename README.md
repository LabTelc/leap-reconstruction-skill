# leap-reconstruction: a Claude Code skill for CT reconstruction with LEAP

This [Claude Code](https://claude.com/claude-code) skill teaches Claude to reconstruct CT and micro-CT scans with
[LEAP](https://github.com/LLNL/LEAP). It is standalone: it bundles a small LEAP reconstruction pipeline (derived from
[RekoSoft](https://github.com/LabTelc/RecoSoft)) and needs nothing but LEAP and a few Python packages. Claude works
through these steps:

1. Inspect a folder of projections.
2. Write the reconstruction JSON.
3. Find the centre of rotation.
4. Preview a few slices and look at them.
5. Run the full reconstruction.
6. Report the result, or diagnose artefacts.

Cone-beam and helical scans are covered, with flat-field calibration, outlier/bad-pixel, ring and deblur corrections,
all LEAP algorithms (FBP and the iterative ones), and data larger than the RAM.

Claude loads the skill by itself when a request is about CT reconstruction, for example:

- "reconstruct the scan in D:\data\bone"
- "the slices have double edges"
- "use RWLS with TV on this"

```
leap-reconstruction/
├── SKILL.md                    workflow, conventions, algorithm choice, artefact diagnosis (what Claude reads)
├── references/
│   ├── config-reference.md     every key of the reconstruction JSON
│   └── leap-python.md          raw LEAP API, only for hand-written LEAP scripts
└── scripts/
    ├── reconstruct.py          reconstruction JSON -> TIFF slices (validate, overrides, chunking, storage)
    ├── leaprecon/              the pipeline: config/schema, geometry, loading, corrections, LEAP, export
    ├── new_config.py           projection folder -> reconstruction JSON (or --inspect)
    ├── estimate_geometry.py    centre of rotation / detector tilt with LEAP, optionally written to the JSON
    ├── sweep.py                reconstruct a slab per parameter value, rank by sharpness (helix centre, pitch sign)
    └── inspect_volume.py       value statistics + overview.png (axial slices, coronal and sagittal sections)
```

## Requirements

- A computer with an NVIDIA GPU (CUDA).
- [Claude Code](https://claude.com/claude-code): the CLI, the desktop app or an IDE extension.
- A Python environment with LEAP 1.26 (`leapct`) and numpy, scipy, tifffile, imageio and pillow. LEAP is compiled
  during the install and needs the CUDA toolkit and a C++ compiler (Visual Studio Build Tools on Windows); see
  [LEAP's install instructions](https://github.com/LLNL/LEAP) if the build fails. With conda:

  ```
  conda create -n leap -c conda-forge python=3.12 numpy scipy tifffile imageio pillow
  conda activate leap
  git clone --branch v1.26 https://github.com/LLNL/LEAP.git
  pip install -v --no-deps ./LEAP
  ```

  `--no-deps` keeps pip from pulling in PyTorch, which the skill does not need. Check the environment:

  ```
  conda run -n leap python -c "import leapctype; print('LEAP OK')"
  ```

  The skill tells Claude to use the conda env `leap`. If you use another environment, tell Claude its name (or put
  it in your `CLAUDE.md`).

## Install

Clone the skill into your personal skills folder (for all your projects):

Windows (PowerShell):

```powershell
git clone https://github.com/LabTelc/leap-reconstruction-skill.git $HOME\.claude\skills\leap-reconstruction
```

Linux / macOS:

```bash
git clone https://github.com/LabTelc/leap-reconstruction-skill.git ~/.claude/skills/leap-reconstruction
```

Or clone it into `.claude/skills/leap-reconstruction` of one project to use it only there (and to share it with that
project's collaborators). Restart Claude Code afterwards. Asking "what skills do you have?" should list
`leap-reconstruction`. To update the skill later, run `git pull` in its folder.

Check the bundled pipeline (it needs no GPU for this):

```
conda run -n leap python ~/.claude/skills/leap-reconstruction/scripts/reconstruct.py --print-schema
```

### Fewer permission prompts (optional)

Claude asks before every command it runs. To allow the skill's scripts without asking, add a rule to
`~/.claude/settings.json` (all projects) or `.claude/settings.local.json` of a project, with the absolute path of the
skill's `scripts` folder:

```json
{
  "permissions": {
    "allow": [
      "Bash(conda run -n leap python /home/me/.claude/skills/leap-reconstruction/scripts/:*)"
    ]
  }
}
```

## Try it

```
Reconstruct the projections in D:\scans\sample01. SOD 120 mm, SDD 800 mm, pixel 0.1 mm, 360° counterclockwise.
Write 16-bit slices to D:\recon\sample01.
```

Claude should go through the steps listed at the top: inspect the folder, write `reconstruction.json`, estimate the
centre of rotation, preview and look at a few slices, then run the full reconstruction. Its report gives the output
folder, the voxel size and what it assumed.

The scripts also work on their own, without Claude: `python scripts/reconstruct.py --help`.

## Relation to RekoSoft

The reconstruction JSON is RekoSoft's format, so a file written by the skill opens in the RekoSoft GUI and a file
saved by the GUI runs here. Over the same data, the bundled pipeline gives the same volumes as RekoSoft's
`reconstruction_cli.py` (bit-identical for cone-beam scans; helical scans differ only by float rounding, below 1e-4 of
the value range). It leaves out what needs more than LEAP: the TIGRE and ASTRA libraries, beam-hardening calibration,
dictionary denoising, the GUI and reconstruction distributed over several GPU computers. A JSON that uses one of these
is rejected with a message saying so.

## Maintaining it

`scripts/leaprecon/config.py` follows RekoSoft's `tasks/reconstruction_config.py` (schema version 1). When the format
changes there, port the change and update `references/config-reference.md` and these sections of `SKILL.md`:

- "Conventions that cause mistakes"
- "Choosing the algorithm"
- "Diagnosing a reconstruction"

## License

MIT License, the same as LEAP's; see `LICENSE`. LEAP itself is © LLNS, LLC and other LEAP Project Developers, under
its own MIT license; this skill only calls it and does not include any of its code. The pipeline in
`scripts/leaprecon` is derived from RekoSoft (same authors) and is published here under the MIT License.
