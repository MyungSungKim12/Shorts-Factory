# Shorts Reliability and Retention Implementation Plan

> **For agentic workers:** Execute by subsystem and verify together before activating production.

**Goal:** Keep publishing verified Shorts when providers are unavailable, without sacrificing visual accuracy or narration quality.

**Architecture:** A small curated reserve stores validated Korean scripts and checksummed, licensed media. Automatic prebuild and just-in-time generation can fall back to unused reserve packages. Original production measures the same-age subscriber conversion separately.

**Tech stack:** Python, SQLite, FFmpeg, YouTube Analytics.

**Spec:** The approved audit priorities: verified reserve → exact opening → natural narration → comparable subscriber conversion.

## Constraints

- Do not change the four-slot schedule, existing reservations, TTS voice/speed, upload quota, or live credentials.
- No reused topic, synthetic evidence, paid test call, or public test upload.
- Keep the fallback scoped to automatic Shorts; never replace an approved manual package or retry an upload with a different topic.

## Implementation and verification

1. Validate reserve manifest, script, licensing and local hashes; exclude uploaded and already-claimed material. Test exhaustion, tampered assets and concurrent slot reuse.
2. Wire automatic staging and direct production; test search quota and wrong-opening fallback with no external requests.
3. Require subject evidence on automatic openings and speak a single Korean hook; test the observed wrong-footage and untranslated-source failures.
4. Compare 48-hour and seven-day engagement/subscriber measurements at like ages; test missing and sparse metrics.
5. Verify the pristine release on the server with isolated data and no publish step. Confirm identical files, service health, configured voice and unchanged cron.
