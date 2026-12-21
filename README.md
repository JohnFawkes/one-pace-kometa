# One Pace Kometa metadata

`build_metadata.py` keeps `one-pace.yml` (a [Kometa](https://kometa.wiki) metadata file) in sync with
[onepace.net/en/watch](https://onepace.net/en/watch). A GitHub Actions workflow runs it daily and commits
any changes.

## What gets updated

For every episode: `title` (with the anime episodes in brackets) and `summary` (the site's description,
followed by the "Covers anime episode(s)" / "Covers manga chapter(s)" lines).

For every season: `title` (with ` (WIP)` while the arc is unfinished) and `summary`.

New episodes and seasons are added; ones that disappear from the site are removed. New seasons get the
poster/background URLs from `assets/` if those images exist, and copy the saga of the season before them.

## Assets

Posters, backgrounds, logos and the theme song live in [`assets/`](assets) and every `url_*` in `one-pace.yml`
points there. To give a new arc artwork, add `assets/posters/NeonVariant/seasons/<season>.png` and
`assets/backgrounds/default/seasons/<season>.png` before the arc appears on the site, or add the `url_*`
lines to the season by hand afterwards.

Everything else is left alone: show-level metadata, posters, backgrounds, sagas, comments and any keys you add
by hand (for example a `url_poster` on an episode).

## Season numbering

Arcs are numbered in the order they appear on the site (Gaimon = 4, Buggy's Crew = 7, and so on, matching
One Pace's own order). Standalone specials (One Piece Fan Letter, April Fools) go into season 0.

## Setup

1. Put `build_metadata.py`, `requirements.txt`, `.github/workflows/update-metadata.yml` and your
   `one-pace.yml` in the repo.
2. In the repo on GitHub: **Settings → Actions → General → Workflow permissions → Read and write permissions**.
3. Run it once from the **Actions** tab ("Run workflow") or wait for the daily schedule.

Point Kometa at the raw file:

```yaml
libraries:
  Anime:
    metadata_files:
      - url: https://raw.githubusercontent.com/JohnFawkes/one-pace-kometa/main/one-pace.yml
```

## Running locally

```bash
pip install -r requirements.txt
python build_metadata.py --dry-run   # show what would change
python build_metadata.py             # write the file
```

## Configuration

All options are at the top of `build_metadata.py`: file name, title format, season renames
(`SEASON_TITLE_OVERRIDES`), per-episode title pins (`EPISODE_TITLE_OVERRIDES`), parts to leave out
(`SKIP_PARTS`), whether to overwrite season summaries, add/remove behaviour, and new-season artwork templates.

`SKIP_PARTS` currently leaves out Long Ring Long Land 00, the untitled 2-minute clip, so that season has 6
episodes. It only applies while the site still lists that part as untitled and short; if One Pace changes it,
the season follows the site again and the run summary shows a warning.

If the site's layout changes and the script can't find the data (or finds far fewer episodes than the file
already has), it exits with an error and doesn't touch the file, so the workflow run shows up as failed.

## Credits

Episode data comes from [One Pace](https://onepace.net).

The artwork was collected by [chase-roohms](https://github.com/chase-roohms) in
[chase-roohms/one-pace-assets](https://github.com/chase-roohms/one-pace-assets) and copied into `assets/`.
The artists:

| Folder Name | Reddit | TPDb |
| ----------- | ------ | ---- |
| NeonVariant | [ChaseDak](https://www.reddit.com/user/ChaseDak/) | [NeonVariant](https://theposterdb.com/user/NeonVariant) |
| jamo | [Organic-Republic-476](https://www.reddit.com/user/Organic-Republic-476/) | [jamo](https://theposterdb.com/user/jamo) |
| Mizzoufan523 | [Mizzoufan523](https://www.reddit.com/user/Mizzoufan523/) | ??? |
