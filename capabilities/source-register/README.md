# Approved primary-source register

The register gives an offline Researcher task the provenance of primary-source documents already collected through a separately approved retrieval workflow. Prepare one JSON file with `schemaVersion: 1` and a `sources` list. Each item gives the project-relative `path`, archive `sha256`, primary-source `url`, `title`, and `version` or retrieval date. Use a clean HTTPS URL. For format conversions, describe the conversion in `version` and keep the original source available for review.

Inspect the archived content and its original source before approving their use. Acquire the register and each document with Toolbox for the same task. Researcher binds each register entry to a selected document hash. It reads the archive offline and checks citations against the approved document excerpts.
