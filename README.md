# leap-reconstruction: a Claude Code skill for CT reconstruction with LEAP

This [Claude Code](https://claude.com/claude-code) skill teaches Claude to reconstruct CT and micro-CT scans with
[LEAP](https://github.com/LLNL/LEAP) through the [RekoSoft](https://github.com/LabTelc/RecoSoft) pipeline. Claude
works through these steps:

1. Inspect a folder of projections.
2. Write the reconstruction JSON.
3. Find the centre of rotation.
4. Preview a few slices and look at them.
5. Run the full reconstruction.
6. Report the result, or diagnose artefacts.

Cone-beam and helical scans are covered, and reconstructions can be spread over GPU workers on the network.

Claude loads the skill by itself when a request is about CT reconstruction, for example:

- "reconstruct the scan in D:\data\bone"
- "the slices have double edges"
- "use RWLS with TV on this"

```
leap-reconstruction/
├── SKILL.md                    workflow, conventions, algorithm choice, artefact diagnosis (what Claude reads)
├── references/leap-python.md   raw LEAP API, only for hand-written LEAP scripts
└── scripts/
    ├── new_config.py           projection folder -> reconstruction JSON (or --inspect)
    ├── estimate_geometry.py    centre of rotation / detector tilt with LEAP, optionally written to the JSON
    ├── sweep.py                reconstruct a slab per parameter value, rank by sharpness (helix centre, pitch sign)
    └── inspect_volume.py       value statistics + overview.png (axial slices, coronal and sagittal sections)
```

## Requirements

- A computer with an NVIDIA GPU (CUDA).
- [Claude Code](https://claude.com/claude-code): the CLI, the desktop app or an IDE extension.
- RekoSoft, branch `new_gui` (it has the `reconstruction_cli.py` that the skill drives):

  ```
  git clone -b new_gui https://github.com/LabTelc/RecoSoft.git RekoSoft
  ```

- RekoSoft's `Rekosoft` conda environment with LEAP 1.26, TIGRE and ASTRA, set up as described in RekoSoft's
  `conda-env.md`. Check it from the RekoSoft folder:

  ```
  conda run -n Rekosoft python reconstruction_cli.py --help
  ```

## Install

Choose one of the two options.

**A. For one RekoSoft checkout (project skill).** Clone the skill into the checkout. Claude Code picks it up when you
start it in the RekoSoft folder, and the scripts find RekoSoft by themselves:

```
cd RekoSoft
git clone https://github.com/LabTelc/leap-reconstruction-skill.git .claude/skills/leap-reconstruction
```

**B. For all your projects (personal skill).** Clone the skill into your personal skills folder and tell it where
RekoSoft is.

Windows (PowerShell):

```powershell
git clone https://github.com/LabTelc/leap-reconstruction-skill.git $HOME\.claude\skills\leap-reconstruction
[Environment]::SetEnvironmentVariable("REKOSOFT_ROOT", "C:\path\to\RekoSoft", "User")
```

Linux / macOS:

```bash
git clone https://github.com/LabTelc/leap-reconstruction-skill.git ~/.claude/skills/leap-reconstruction
echo 'export REKOSOFT_ROOT=/path/to/RekoSoft' >> ~/.bashrc
```

Restart Claude Code afterwards. Asking "what skills do you have?" should list `leap-reconstruction`. To update the
skill later, run `git pull` in the skill folder.

### Fewer permission prompts (optional)

Claude asks before every command it runs. To allow the reconstruction commands without asking, add them to
`.claude/settings.local.json` in the RekoSoft folder (or `~/.claude/settings.json` for all projects). Adjust the
script path to where you cloned the skill:

```json
{
  "permissions": {
    "allow": [
      "Bash(conda run -n Rekosoft python reconstruction_cli.py:*)",
      "Bash(conda run -n Rekosoft python .claude/skills/leap-reconstruction/scripts/:*)"
    ]
  }
}
```

### GPU workers (optional)

To reconstruct on several computers, set up the RekoSoft workers and a cluster file as described in RekoSoft's
`docker/README.md`. Then set `RECOSOFT_TOKEN` (and `RECOSOFT_CLUSTER`) in the environment that Claude Code runs in.
The skill adds `--cluster` to long runs when you ask for it.

## Try it

```
Reconstruct the projections in D:\scans\sample01. SOD 120 mm, SDD 800 mm, pixel 0.1 mm, 360° counterclockwise.
Write 16-bit slices to D:\recon\sample01.
```

Claude should go through the steps listed at the top: inspect the folder, write `reconstruction.json`, estimate the
centre of rotation, preview and look at a few slices, then run the full reconstruction. Its report gives the output
folder, the voxel size and what it assumed.

## Maintaining it

The skill relies on RekoSoft's CLI and JSON schema: `tasks/reconstruction_config.py` and
`utils/ReconstructionDictionaryDescription.md`. When options or defaults change there, update these sections of
`SKILL.md`:

- "Conventions that cause mistakes"
- "Choosing the algorithm"
- "Diagnosing a reconstruction"

## License

MIT License, the same as LEAP's; see `LICENSE`. LEAP itself is © LLNS, LLC and other LEAP Project Developers, under
its own MIT license; this skill only calls it and does not include any of its code.
