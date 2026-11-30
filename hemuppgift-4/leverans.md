# Hemuppgift 4: deployment, polering och paketering

Koden byggdes på `scan-and-delete` och är mergad till main. Live på https://github.com/daggmask/git-janitor/releases/latest.

## Steg 1: implementation

Det som saknades för en demonstrerbar version:

- `--json`. CLAUDE.md säger att utdata för skript ska vara en egen flagga. Ger `worktrees` med status och orsak per mapp, och `removals` med resultatet av `--delete`.
- En `--target` som inte finns försvann tyst, och orsaken sa "use --target" fast man redan angett det. Nu står det `target not found here: origin/dev`.
- Separata kloner listas men tas aldrig bort. Det är medvetet kvar och står under Limitations i README.

## Steg 2: deployment

GitHub Releases, eftersom det är ett CLI-verktyg. PyPI är förberett men avstängt tills det är konfigurerat.

- `ci.yml`: ruff, mypy och pytest på Windows, macOS och Linux, Python 3.11 och 3.13. Körs vid push till main och på PR. Har nu `permissions: contents: read`.
- `release.yml`: startar när CI blivit grön efter en push till main. Bygger wheel och sdist och skapar releasen `v<version>` om taggen inte redan finns. Inga hemligheter, den använder bara `GITHUB_TOKEN`.
- PyPI-jobbet använder trusted publishing, så ingen token sparas. Det körs bara när repo-variabeln `PUBLISH_TO_PYPI` är `true`.
- Versionen står bara i `src/git_janitor/__init__.py`. Den stod tidigare även i `pyproject.toml` och kunde glida isär.

Verifierat på GitHub:

- Mergen till main: CI grön på alla sex kombinationer, och sedan skapades `v0.1.0` med wheel och sdist.
- Ändring och push till main (version 0.1.1): CI grön igen, och `v0.1.1` skapades utan att jag gjorde något mer.
- Installation med `pipx install <release-url>` på en dator där bara Python fanns. `git janitor scan` på demomappen gav samma tabell som lokalt.

## Steg 3: polering

Uppgiftens prompt kördes av en agent med ren kontext, utan mina egna fynd, så att den inte bara skulle bekräfta dem. Jag lade till en sjätte punkt: allt som kan få verktyget att radera något som säkerhetsreglerna i CLAUDE.md säger ska stå kvar. Agenten fick inte ändra något. Den bekräftade de tre översta fynden genom att köra dem mot temporära repon, och jag bekräftade dem igen innan jag rättade.

### Åtgärdat

| # | Fil | Fynd | Åtgärd |
|---|---|---|---|
| 1 | `git.py`, `changed_file_count` | **Radering av otrackade filer.** Med `status.showUntrackedFiles=no` i repot visade `git status` ingenting. Worktreen blev SAFE och `git worktree remove` raderade filerna. | `--untracked-files=all --ignore-submodules=none` sätts alltid. |
| 2 | `git.py`, `scan.py`, `analysis.py` | **Radering av opushade commits.** Ett ignorerat nästlat repo (en klon i `vendor/`) syntes inte, och raderades med sina commits. | Ny fråga `ignored_folders` (`status --ignored=matching`). Hittas ett repo i en ignorerad mapp blir det KEEP med `ignored repository inside: vendor/lib`. |
| 3 | `git.py`, `_noninteractive_git_env` | **Fel repo.** `GIT_DIR` och `GIT_WORK_TREE` från anroparen (hooks, IDE-terminaler) följde med till varje git-anrop, så svaren kunde gälla ett annat repo. | De miljövariablerna tas bort innan git startas. |
| 4 | `git.py`, `GitError.last_line` | **Otydligt fel.** Vid "dubious ownership" blev orsaken `git failed: git config --global --add safe.directory ...`, alltså tipsraden i stället för felet. | Sista raden som börjar med `fatal:` eller `error:` visas. |
| 5 | `cli.py` | **Otydligt fel.** Utan git på PATH fick varje rad orsaken `git failed: [WinError 2] ...`. | Kontroll före scanningen: `error: git not found on PATH`, exit 2. |
| 6 | `scan.py`, `analysis.py` | **Otydligt fel.** En `--target` som inte fanns togs bort tyst. | `target not found here: origin/dev`. |
| 7 | `cli.py` | **Edge case.** Mapp- och felnamn skrevs ut som Rich-markup. En mapp som heter `app[red]` försvann ur tabellen. | `rich.markup.escape` på allt som kommer utifrån. |
| 8 | `fs.py`, `_walk_for_git_folders` | **Felhantering.** `(folder / ".git").exists()` låg utanför `try`, så en mapp utan åtkomst kraschade scanningen. | Fångar `OSError` och går vidare. |
| 9 | `pyproject.toml` | **Hårdkodat två gånger.** Versionen stod både i `pyproject.toml` och `__init__.py`. | Hatchling läser den från `__init__.py`. |

Varje fix har ett test. För 1 till 4, 7 och 8 backade jag fixen tillfälligt och såg testet bli rött.

Fix 2 hittade ett eget fel på vägen: `--ignored=matching` vägrar köra när repot har `showUntrackedFiles=no`. Testet för fix 1 fångade det. Worktreen blev då KEEP med ett git-fel, så inget raderades, men frågan sätter nu `--untracked-files=normal` själv.

Ett beslut jag tog: vanliga ignorerade filer (`bin/`, `node_modules/`, en lokal `.env`) blockerar inte. Gör de det blir nästan varje worktree KEEP och verktyget blir oanvändbart. Det står under Limitations i README.

### Kvar, med åtgärd

| # | Fil | Fynd | Föreslagen åtgärd |
|---|---|---|---|
| 1 | `analysis.py`, `fs.py` | ZOMBIE avgörs av `is_dir()`. En USB-disk som inte är redo ser ut som en borttagen mapp, och `git worktree prune` tar då bort metadata för en worktree som bara är tillfälligt borta. | ZOMBIE bara när git själv säger `prunable` och enheten finns. |
| 2 | `fs.py`, `check_folder_free_by_renaming` | Om namnbytet tillbaka misslyckas ser nästa scan mappen som borta och prunar den. | Leta efter `<namn>.janitor-*` och ge KEEP med "flytta tillbaka". |
| 3 | `scan.py`, `clean.py` | Worktrees utanför ROOT kan tas bort, eftersom de kommer från huvudrepots lista. | Bara ta bort och pruna det som ligger under ROOT. |
| 4 | `scan.py` | `is_dir()` kan kasta `PermissionError` utanför `try` i `_gather_worktree_facts`. | Fånga `OSError` där och ge KEEP. |
| 5 | `git.py` | Ingen timeout. En hängd nätverksdisk låser scanningen. | `timeout=` och en `--git-timeout`. |
| 6 | `git.py` | Remoten heter alltid `origin`. Repon med `upstream` blir alltid KEEP. | Läs `refs/remotes/*/HEAD`. |
| 7 | `fs.py` | Alla rename-fel rapporteras som "in use by another program". | Skilj ut `FileExistsError` och visa `strerror`. |
| 8 | `scan.py` | En worktree utan commits ger ett git-fel i stället för en tydlig orsak. | KEEP med "no commits yet". |
| 9 | `git.py` | `--target` som börjar med `-` tolkas som en flagga. | Avvisa i `cli.py`. |
| 10 | `fs.py` | `bin`, `obj` och punktmappar hoppas över utan att det syns, och `idle_days=3` står på två ställen. | `--exclude` och en gemensam konstant. |

Säkerhetsmässigt är 1 till 3 viktigast. De ändrar vad som raderas, så de bör göras som en egen ändring med egna tester och inte klämmas in här.

## Steg 4: paketering

- README skriven om: vad det gör, krav, installation från release, alla flaggor, statusar, när något räknas som säkert, JSON-formatet, begränsningar och hur releaser görs. CI- och release-badge överst.
- Känsliga filer: inga hemligheter, nycklar eller `.env` i git. En lokal `python -m build` drog med sig otrackade filer under `.claude/` och hemuppgiftsmapparna i sdist. Nu har sdist en vitlista (`src`, `tests`, README, LICENSE, pyproject).

### CV-punkt

> Designade och utvecklade git-janitor, ett CLI-verktyg i Python (Typer, Rich, git CLI, pytest, GitHub Actions) med hjälp av agentdriven utveckling (Claude Code). Verktyget hittar gamla git-worktrees och avgör per mapp om den är säker att ta bort, med bevisad merge via git cherry och patch-id även för squash-merges, och tar bort dem utan att riskera opushat eller ocommittat arbete. Tillgängligt på github.com/daggmask/git-janitor.

Kortare variant:

> Designade och utvecklade git-janitor, ett säkert städverktyg för git-worktrees i Python och GitHub Actions, med agentdriven utveckling (Claude Code). Det avgör per mapp om den kan raderas och varför, och är tillgängligt på github.com/daggmask/git-janitor.

## Steg 5: demo

Demon visas live i terminalen. `make_demo.py` bygger en mapp med en worktree för varje status:

```powershell
python hemuppgift-4/make_demo.py C:/Temp/janitor-demo
git janitor scan C:/Temp/janitor-demo
```
