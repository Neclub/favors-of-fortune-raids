# Favors of Fortune Raids — system

This project is a static website of EverQuest staff raid writeups for the Favors of Fortune expansion. Each writeup is stored as structured data, then shown in the browser with live spell icons, spell IDs, and spell details from EQResource.

The public site is https://neclub.github.io/favors-of-fortune-raids/.

The same spell data also feeds an Excel workbook and a Word writeup. `data/raids.json` is the copy those three outputs share. Python scripts refresh that file from the EverQuest forums and from the live client spell files. The website itself does not talk to those sources. It only reads `data/raids.json`.

## How the pieces fit

```mermaid
flowchart LR
  forums["EverQuest staff posts"]
  notes["Info note files and exclusions"]
  patch["Daybreak live spell files"]
  eqr["EQResource spell pages"]
  audit["scripts/AuditAndAmend.py"]
  json["data/raids.json"]
  site["index.html + js/app.js"]
  xlsx["Info/FoF_Raid_Spells.xlsx"]
  docx["Info/FoF_Raid_Mechanics.docx"]
  pages["GitHub Pages"]

  forums --> audit
  notes --> audit
  patch --> audit
  eqr --> audit
  audit --> json
  audit --> xlsx
  audit --> docx
  json --> site
  site --> pages
```

A local run of `AuditAndAmend.bat` checks forums and spells, then asks before publishing. The GitHub Action checks only the live spell files, and only publishes when those files changed.

## Repository layout

| Path | Role |
| --- | --- |
| `index.html` | Page shell: sidebar, writeup, spell panel |
| `css/site.css` | Dark layout, navigation, search, spell cards |
| `js/app.js` | Loads `data/raids.json` and renders the site |
| `data/raids.json` | Writeups and the spell catalog the site uses |
| `data/changelog.json` | Dated spell-data changes, plus the note shown after automatic updates end |
| `data/spell_status.json` | Last-checked and last-changed dates shown on the website |
| `data/patch_state.json` | Fingerprint of the live spell files last applied |
| `Info/FoF_Raid_Writeups.txt` | Forum URLs the auditor checks |
| `Info/Forum Posts/*.txt` | Saved plain-text copy of each staff writeup |
| `Info/*.txt` note files | Hand-written spell IDs the staff post does not name cleanly |
| `Info/NonFoF_RaidSpells.txt` | Spell IDs and names to leave off the site |
| `Info/FoF_Raid_Spells.xlsx` | One sheet per raid, plus a Spell Data Changelog sheet |
| `Info/FoF_Raid_Mechanics.docx` | Word writeup whose effect lines are synced from `raids.json` |
| `Info/Audit Logs/` | One text log per `AuditAndAmend` run |
| `scripts/` | Fetch, compare, parse, and rebuild tools |
| `AuditAndAmend.bat` | Windows launcher for a full local audit |
| `RestoreBackup.bat` | Puts the site files back from a local backup |
| `.github/workflows/monthly-spell-update.yml` | Scheduled live-spell update |

Git ignores `Info/Spell Downloads/` and `Info/Backups/`. Those folders exist only on the machine that ran the scripts. Spell downloads are the raw client files. Backups are the site files taken at the start of a run that found changes.

## The website

`index.html` is three columns:

1. **Sidebar.** Brand, a link to the spell spreadsheet, last-checked and last-changed date chips, a spell search box, a Spell Data Changelog item, and the tier navigation.
2. **Writeup.** The selected raid: title, giver, requirements, a link to the forum post, then stages and a key-mechanics list.
3. **Spell panel.** Empty until a spell is hovered or focused. It then shows icon, name, live ID, effect slots, and the saved detail rows.

`js/app.js` fetches `data/raids.json`, `data/spell_status.json`, and `data/changelog.json` on load. There is no build step and no server. Opening `index.html` through a local web server, or through GitHub Pages, is enough. A plain `file://` open can fail because browsers block `fetch` of a local JSON file.

The date chips show the last-checked and last-changed dates in Central Time. The Spell Data Changelog view lists recorded spell-data changes by date, newest first. If none have been recorded, the view says so. After automatic updates end, the changelog also shows that spell data is no longer updated automatically.

### Navigation

Tiers come from `data.tiers`. Tier 1 starts open. Tier 2 and Tier 3 start collapsed. Choosing a raid sets the URL hash to that raid id, for example `#siren`, and renders the writeup. Choosing Spell Data Changelog sets the hash to `#changelog`. The Back and Forward buttons use `hashchange` and `popstate`. An unknown hash falls back to the first raid in Tier 1.

On a narrow window (860px and below) the sidebar stacks above the writeup, and the spell panel becomes a fixed bar at the bottom of the screen.

### Spell search

Search runs against an index built at startup. For every raid, the script walks stage titles, block titles, prose, bullets, spell names, and the key-mechanics rows. Any spell name found in that text is recorded as appearing in that raid.

The box matches a spell name substring, or the start of a spell ID when the query is all digits. Results are capped at 25. A name with several IDs shows one ID until the user expands it. Choosing a raid button opens that writeup, scrolls to the first matching spell, and fills the spell panel with the IDs currently shown.

Keyboard: Arrow Down moves into the raid buttons, Arrow Up returns to the box, Enter opens the first raid button, Escape clears the search.

### How a spell becomes a link

When the page draws a string, it looks that string up in `data.spells`:

- If the whole string is a spell name, the whole string is one link. When that name has exactly one spell, the first effect is appended after an em dash.
- Otherwise the script scans for known names, longest name first. A name is eligible for an inline scan only when it contains a space or is longer than 8 characters. A hit must sit on a word boundary: the character before and after cannot be a letter, digit, or apostrophe. Overlapping hits are skipped.

Each link shows one icon per distinct icon URL, the spell name, and the live IDs in parentheses. One match links to that spell’s EQResource page (`source=live`). Several matches link the name to an EQResource name search, and each ID still links to its own page. Hovering the name shows every match. Hovering one ID shows only that match.

A bullet can also carry an explicit `spell` name. When the bullet text is not already that name, the page adds a nested list of that spell’s IDs and effects. `spellNames` on a block does the same under the heading when a name has more than one match.

The spell card strips a stray `function degreesToRadians...` tail from detail text and turns `&deg;` and `&amp;` into `°` and `&`. That tail is leftover page script that sometimes arrives inside an EQResource field.

Block `kind` is `mechanic`, `actor`, `add`, or `group`. The class is applied for styling. Actors are named creatures. Groups and adds are section labels the parser chose not to treat as spells. Mechanics are the headings that can carry spell links.

## `data/raids.json`

Top-level keys:

- `title` — `"Favors of Fortune Raids"`.
- `spells` — an object keyed by spell name. Each value is a list of matches, because one name can exist as more than one live spell.
- `tiers` — Tier 1, Tier 2, and Tier 3, in that order. Each tier has `id` (`t1`, `t2`, `t3`), `label`, and `raids`.

A spell match:

| Field | Meaning |
| --- | --- |
| `id` | Live spell ID as a string |
| `icon` | Absolute EQResource icon URL |
| `effect` | First effect slot, shown in the writeup when there is one match |
| `url` | `https://spells.eqresource.com/spells.php?id=ID&source=live` |
| `slots` | Every effect slot, in page order |
| `details` | `{label, value}` rows such as description, land messages, mana, cast time, duration, skill, target, range, resist, restrictions |

A raid:

| Field | Meaning |
| --- | --- |
| `id` | Stable key used in the URL hash and in scripts |
| `title` | Full staff title |
| `short` | Sidebar label |
| `forum` | Thread URL |
| `giver` | `Raid Giver:` or `Quest Giver:` line |
| `requirements` | `Requirements:` line |
| `stages` | `{title, blocks}` list |
| `summary` | Key mechanics as `{name, effect}`. Rows whose name starts with `Stage ` are dropped |

A block:

| Field | Meaning |
| --- | --- |
| `kind` | `mechanic`, `actor`, `add`, or `group` |
| `title` | Heading text |
| `spellNames` | Spell names linked from this heading, including manual links that are not the heading itself |
| `prose` | Paragraphs under the heading |
| `bullets` | Nested `{text, spell, children}` |

### The nine raids

| Tier | id | Sidebar name | Encounter |
| --- | --- | --- | --- |
| 1 | `siren` | Siren Sisters | Plane of Desire Raid 1 |
| 1 | `dipuc` | Dipuc, General of Scorn | Plane of Desire Raid 2 |
| 1 | `love` | Scorn, Queen of Thorns | Plane of Love Raid 1 |
| 2 | `moruuk` | Moruuk and Sorshkah | Plane of Greed Raid 1 |
| 2 | `taurlton` | Taurlton, the Doorman | Plane of Greed Raid 2 |
| 2 | `vazaelle` | Fractured Vazaelle | Plane of Madness Raid 1 |
| 3 | `chronicles` | Chronicles of War | Plane of Guile Raid 1 |
| 3 | `eriak` | Eriak Zek | Plane of Guile Raid 2 |
| 3 | `xev` | Xev Tests Fate | Plane of Luck Raid 1 |

The forum URL list is `Info/FoF_Raid_Writeups.txt`, one URL per line. Lines starting with `#` are ignored. A URL is used only when its thread id matches a raid already in `raids.json`. Adding a tenth raid means adding the raid object, the short name in `scripts/build_site_data.py` and `scripts/build_spreadsheet.py`, a forum URL, and a `Info/Forum Posts/<id>.txt` baseline.

## Update pipeline

`AuditAndAmend.bat` runs `scripts/AuditAndAmend.py`. Flags:

| Flag | Effect |
| --- | --- |
| *(none)* | Check forums and spells. Ask before git commit and push. |
| `--spells-only` | Leave writeups alone. Still update spell data. |
| `--publish` | Commit and push when something changed, without asking. |
| `--restore` | Interactive restore. `RestoreBackup.bat` passes this flag. |

The full run:

1. Find the default Firefox profile from `%APPDATA%\Mozilla\Firefox\profiles.ini` and read `cookies.sqlite` for `everquest.com` and `eqresource.com`. A copy of the database is preferred so Firefox can stay open. If that copy fails, the script opens the database read-only.
2. A full run stops if Firefox has no saved login for either site. A `--spells-only` run continues with empty cookies, because the live spell files do not need a login. Spell pages still need an EQResource login when the script has to open them.
3. Copy `data/raids.json`, `data/changelog.json`, `data/spell_status.json`, the workbook, the Word file, and `Info/Forum Posts/` into `Info/Backups/<timestamp>/`. If the run finds nothing to change, that backup is deleted.
4. **Forums**, unless `--spells-only`. For each URL, download the linked post, or the opening post of the thread. The post counts as a writeup only when it contains a `Stage ` line or `The Echoes`, and the first 60 lines contain `Raid Giver:`, `Quest Giver:`, or `Requirements:`. Known forum typos in `spell_notes.py` are applied before the comparison. If the text differs from `Info/Forum Posts/<id>.txt`, the post is parsed and merged into the raid. A post that is too short, incomplete, or fails to parse is left unchanged. The saved text file is updated when a real writeup was read.
5. Scan later staff replies on the thread. Replies from a staff banner that mention mechanic or spell changes are logged. A reply that says a spell ID was renamed is applied only when the live spell files list that ID under the new name.
6. **Spells.** Point every saved URL at the live EQResource page. Skip IDs and names listed in `Info/NonFoF_RaidSpells.txt`, and skip entries whose effect is `Place Holder`.
7. Download the live client spell files (see below). Compare each kept spell to those files. Scalar fields (mana, duration, target, resist, description, and the rest) are written from the files. Slot text and icons stay as they are unless the file compare says `Icon` or `Slots` changed. Only those spells get an EQResource page fetch. If the spell files cannot be downloaded and no previous download exists, every spell page is fetched instead.
8. Load spell IDs from the Info note files. Add any new names that showed up in an updated writeup, plus any note-file names that are not on the site yet. A name with more than four live IDs is treated as ambiguous and is not added. Names are resolved in the spell files when those files loaded. Otherwise the script searches EQResource.
9. Re-apply the manual heading, bullet, and child spell links in `scripts/spell_notes.py`.
10. After the spell check, write `lastChecked` in `data/spell_status.json`. If the saved spell data changed, append those rows to `data/changelog.json` and set `lastChanged`. Forum-only writeup updates do not create changelog rows.
11. If forums or spells changed, write `data/raids.json`, run `apply_spell_exclusions.py`, rebuild the workbook, and sync the Word file. Write `Info/Audit Logs/AuditAndAmend-YYYY-MM-DD-HHMM.txt`.
12. Publish only from the `main` branch. The commit author is `Neclub <18217817+Neclub@users.noreply.github.com>`. The commit message is `Update the site from the latest forum posts and live spell pages.` A failed push leaves the commit on the computer. A `--publish` run also commits a last-checked date change.

Publishing stages a fixed list: `data/raids.json`, `data/changelog.json`, `data/spell_status.json`, the workbook, the Word file, `Info/NonFoF_RaidSpells.txt`, `Info/Forum Posts`, the six note files, `js/app.js`, `css/site.css`, `index.html`, and the audit, changelog, spreadsheet, spell-note, exclusion, and Word-sync scripts. `data/patch_state.json` is committed by the GitHub Action, not by this publish step.

`RestoreBackup.bat` lists backups newest first, restores the chosen folder over the live site files, and can publish that restored copy.

## Live spell files

`scripts/compare_spells.py` reads the Daybreak patch manifest and downloads four client files:

- `spells_us.txt` — one spell per line, caret-separated, Windows-1252. A spell row needs at least 160 columns and a numeric ID.
- `spells_us_str.txt` — string table messages (cast, land, wear off).
- `dbstr_us.txt` — descriptions, categories, spell lines, stacking names.
- `SpellStackingGroups.txt` — stacking rules.

The manifest URL is `http://manifest.patch.daybreakgames.com/patch/sha/manifest/eq/eq-en/live/eq-en.sha.soe` for live. Test and beta use `eq-en-test` and `eq-en-beta`. The manifest may be LZMA-compressed (`FORMAT_ALONE`). Each file record’s hash becomes a path on `http://eq.patch.daybreakgames.com/patch/sha/eq/eq.sha.zs/`. Downloads land in `Info/Spell Downloads/<server>/`.

Running the script directly writes two CSV reports under `Info/Spell Compare/`:

```text
py -3 scripts/compare_spells.py live
py -3 scripts/compare_spells.py test
py -3 scripts/compare_spells.py beta
```

The diff CSV is `Spell`, `Spell ID`, `Field`, `Website`, `Downloaded`. The data CSV is the full decoded spell table for spells that appear on the site. The user agent is `Quicksilver Player/1.0.3.183`, matching the game launcher.

`scripts/check_patch.py` does not download the spell bodies. It fingerprints the four file paths in the live manifest and compares that SHA-256 to `data/patch_state.json`. It prints `changed=true` or `changed=false`, writes a GitHub Actions output when `GITHUB_OUTPUT` is set, and writes the new fingerprint to `--candidate`. The saved state file is replaced only after a successful update, so a failed run is retried next time.

Decoded fields include class and deity lists, cast and recast times, duration formulas, resist type, target type, icon number, stacking, and effect slots. Effect text is formatted to match the EQResource wording the site already stores, including special cases for cast-another-spell effects, silence, root, fling, and limit effects.

## Forum parsing

`scripts/forum_writeup.py` turns a staff post into stages.

HTML from the forum is flattened in `AuditAndAmend.py` first. Lists become indented bullets using `•`, `◦`, `■`, and `▪`. Spoilers are skipped. `Raid Giver:`, `Quest Giver:`, `Requirements:`, and `Strategy:` are joined with the following line when the forum split them. Soft line breaks inside a paragraph are joined back together.

`parse_lines` then:

- Drops the background and encounter overview.
- Splits on `Stage …` headings. `The Echoes` counts as a stage heading.
- Stops at `Spoiler:`.
- Skips the achievements section.
- Reads `Key Mechanics Summary` as name/effect pairs. A name longer than ten words, or a name that ends with a period, ends the summary.
- Treats a line ending in a colon, or a short title-case line, as a block heading.
- Nests bullets by mark depth.
- Classifies headings. Category labels and known add names (`books`, `wagerlings`, `tick-tock bomb`, and the rest of `ADD_NAMES` / `CATEGORIES`) stay unlinked. Other headings with bullets become mechanics. Long flavor paragraphs become actors.
- Pulls extra spell-like names out of phrases such as `casts`, `causes`, `afflicted with`, and parenthetical titles.

When a new post replaces a raid, `merge_stages` keeps manual `spellNames` that are not the heading text, and keeps a bullet’s `spell` link when the bullet text did not change. Heading renames in `HEADING_RENAMES` (`Sick` → `Queasy` on Moruuk, `Spite` → `Spite of Meldrath` on Chronicles) are treated as the same block so those manual links survive.

## Manual spell links and exclusions

Staff posts often describe a mechanic without using the in-game spell name. Two files cover that.

**Note files**, read by `scripts/spell_notes.py`:

- `Info/Scorn, Queen of Thorns.txt`
- `Info/Chronicles of War.txt`
- `Info/SirenSisters_Missingspells.txt`
- `Info/Moruuk and Sorshkah.txt`
- `Info/Fractured Vazaelle.txt`
- `Info/Taurlton, the Doorman.txt`

A heading line sets the current spell name. A later line containing `spells.eqresource.com/spells.php?id=NNNN` attaches that ID. Headings `remove`, `malaise`, parenthetical notes, and bare ID lines are skipped.

`SPELL_CORRECTIONS` in the same script pins specific links the notes and the posts still get wrong: heading renames, `spellNames` on a heading, a spell on a bullet that starts with a given prefix, or a spell on a child bullet. Examples: `Coerced Loyalty` on Scorn’s rapid-fire charm line, `Grasping Mist` under Silencing Mist, `Sickening Glob` under Sneeze, `Single Out Impact` on the Hulking Bruiser landing line.

**Exclusions** live in `Info/NonFoF_RaidSpells.txt`. Any line that starts with a spell ID is excluded. A line that starts with `Sneeze` also excludes the name `Sneeze`, because that word is a mechanic description. `OLD SPELLS` lines contribute every number in the line. `apply_spell_exclusions.py` deletes those IDs from `raids.json` and strips the matching hyperlinks and ID paragraphs from the Word file. Sneeze ID `39118` is removed as well when the Sneeze name is excluded.

Placeholder effects (`Place Holder`) are left out of the spell audit so unfinished EQResource rows are not written over real data.

## Workbook and Word file

`scripts/build_spreadsheet.py` rebuilds `Info/FoF_Raid_Spells.xlsx` with one sheet per raid: Siren Sisters, Dipuc, Scorn, Moruuk and Sorshkah, Taurlton, Fractured Vazaelle, Chronicles of War, Eriak Zek, Xev Tests Fate. A final **Spell Data Changelog** sheet lists dated spell-data changes from `data/changelog.json`, newest first. Columns are Date, Spell, Spell ID, Field, Previous, and New. If no spell-data changes have been recorded, that sheet says so. After automatic updates end, the sheet also shows that spell data is no longer updated automatically. Columns on each raid sheet are Spell, Spell ID, Spell information, Counters, Duration, Land on You, Land on Other, and Wear off. The ID cell links to the live EQResource page. Spell order follows the first time each name appears in that raid’s writeup, using the same longest-name scan as the website. Rows for the same spell name share a band color. Cached EQResource HTML under `%TEMP%\fof-posts\searches` and `%TEMP%\fof-posts\spellpages` can fill gaps when `raids.json` has no slots.

`scripts/sync_word_effects.py` walks `Info/FoF_Raid_Mechanics.docx`. Where a paragraph has a spell-name hyperlink, an ID in parentheses, and a dash, the effect text after the dash is replaced with the site’s slot text. A line that already starts with the first slot and continues with more detail is left alone. A following line that repeats `id — effect` under a heading that already shows that same ID is removed. Mid-sentence mentions such as “Spawns Name (id) every 270 seconds” are left alone.

Both files are updated only at the end of an audit that found changes. They can also be run on their own:

```text
py -3 scripts/build_spreadsheet.py
py -3 scripts/sync_word_effects.py
py -3 scripts/apply_spell_exclusions.py
```

Python packages for those scripts are `openpyxl` and `python-docx`. Everything else in `scripts/` uses the Python standard library. The GitHub Action installs both packages on Python 3.12.

`scripts/build_site_data.py` is a separate rebuild of `data/raids.json`. It imports `%TEMP%\fof-posts\build_raid_doc.py` and merges spell pages from `build_spreadsheet.load_pages`. The regular audit does not call it. The audit edits the existing JSON in place so manual links survive.

## GitHub Action

`.github/workflows/monthly-spell-update.yml` is named for a monthly idea, and the schedule is daily.

- Cron: `0 18 * * *` (18:00 UTC every day). That is noon CST, and 1:00 PM during daylight saving time.
- Scheduled checks run through December 31, 2027, using the Central Time calendar date.
- `workflow_dispatch` runs it immediately from the Actions tab.
- `contents: write` so the job can commit.

On a schedule after December 31, 2027, the job stops checking spell files. It writes the changelog note `Spell data is no longer updated automatically.`, rebuilds the workbook, and publishes that note once. Later scheduled runs do nothing after the note is saved. A manual dispatch still works.

Before that end date, `check_patch.py` compares the live manifest to `data/patch_state.json`. A successful check writes `lastChecked`. The spell update runs when the fingerprint changed, or when the run was dispatched by hand. The update command is:

```text
python scripts/AuditAndAmend.py --spells-only --publish
```

Changelog rows and `lastChanged` are written only when that update finds spell-data differences. A check that finds no spell-data change updates only the last-checked date.

After a successful update, the candidate fingerprint is copied onto `data/patch_state.json`. The check commit message is `Record the live spell file check.` The Action sets `git config` for that commit. `AuditAndAmend.py` sets the author only for its own commit, with `git -c`, and does not change git config.

The Action runner has no Firefox profile, so forum checks are skipped and EQResource page fetches run without cookies. Scalar spell updates still come from the public patch files. A spell whose icon or slots changed, or a brand-new spell name, needs a readable EQResource page. If that page is blocked, the file-derived values are still applied and the page fields are left as they were.

## What to edit by hand

| You want to change | Edit |
| --- | --- |
| Wording that staff posted | The forum post. The next full audit copies it. Editing only `raids.json` will be overwritten when that post changes. |
| A spell the post names badly | The matching note file, and `SPELL_CORRECTIONS` if the link must sit on a specific bullet |
| A spell that shares a name but is not this raid | `Info/NonFoF_RaidSpells.txt` |
| How the page looks or how search works | `css/site.css` or `js/app.js` |
| Which forum threads are checked | `Info/FoF_Raid_Writeups.txt` and the matching raid in `data/raids.json` |
| Effect numbers after a patch | Run `AuditAndAmend.bat`, or wait for the daily noon Central Action through December 31, 2027 |

Do not hand-edit spell slots in `raids.json` if the next audit will see the same values in the client files. The file compare writes those fields again.

## Local commands

From the project folder, with Python 3:

```text
AuditAndAmend.bat
RestoreBackup.bat
py -3 scripts/AuditAndAmend.py
py -3 scripts/AuditAndAmend.py --spells-only
py -3 scripts/check_patch.py
py -3 scripts/spell_changelog.py --mark-checked
py -3 scripts/compare_spells.py live
```

Before a full audit, sign in to the EverQuest forums and EQResource in Firefox and choose to stay logged in. If Firefox locks its cookie database, close Firefox and run the batch file again. If Word or Excel has the writeup or workbook open, a restore or a rebuild can fail with a permission error. Close the file and run it again.

Logs print to the console and to `Info/Audit Logs/`. A line prefixed with `-` is the previous text. A line prefixed with `+` is the new text.
