"""Standalone LEAP reconstruction from a RekoSoft reconstruction JSON (derived from https://github.com/LabTelc/RecoSoft).

    from leaprecon import config, pipeline
    cfg, notes = config.load_config("scan.json")      # migrated + validated (paths as written in the file)
    pipeline.reconstruct(cfg)                        # writes Result.TempFolder/slice_NNNN.tif

reconstruct.py resolves relative paths against the JSON's folder and is the usual entry point.
"""
