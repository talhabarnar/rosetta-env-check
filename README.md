# rosetta-env-check

**Will your conda, Python and R environments still run after Rosetta 2 is gone?**

macOS 27 is the last macOS with full Rosetta 2 support. From macOS 28, Intel-only (x86_64) code stops running on Apple Silicon Macs, except for a small set of old games. Plenty of tools already check the apps in `/Applications`. This one checks what those tools skip: **the environments you do your work in.**

- conda / mamba / micromamba environments, including ones made with `CONDA_SUBDIR=osx-64`
- Python virtualenvs, pipx, Poetry and pyenv installs (compiled `.so` extensions included)
- packages installed straight into a Python with `pip install` (pip's user folder, python.org Python, Homebrew Python)
- R package libraries and R.framework
- Intel Homebrew in `/usr/local`

For each environment it reads the architecture of every binary and tells you whether it is native, mixed or Intel-only, **which package** each Intel-only file belongs to, and how to rebuild the environment natively. For Bioconda packages, it checks live data from [BioArm](https://talhabarnar.github.io/bioarm/) to say whether a native `osx-arm64` build exists.

```
rosetta-env-check 0.1.1  ·  macOS 27.2  ·  Apple Silicon  ·  Rosetta installed

conda     INTEL   ~/miniforge3/envs/rnaseq
          0 native/universal, 412 Intel-only binaries · python x86_64 · 38 of 40 conda packages are osx-64
          - samtools 1.17 (bioconda)               native osx-arm64 build available (1.25)
          - python 3.11.6 (conda-forge)            check: conda search --platform osx-arm64 python
          ...
          Rebuild natively (the old environment is left untouched):
            conda env export -p ~/miniforge3/envs/rnaseq --from-history > rnaseq.yml
            CONDA_SUBDIR=osx-arm64 conda env create -n rnaseq-arm64 -f rnaseq.yml
            conda activate rnaseq-arm64 && conda config --env --set subdir osx-arm64

conda     OK      ~/miniforge3
          1203 native/universal, 0 Intel-only binaries · python arm64

2 environment(s) scanned, 1 need attention before Rosetta ends (after macOS 27).
```

## Run it

No install needed: it is a single Python file with no dependencies, and works with the Python that ships with macOS.

```sh
curl -LO https://raw.githubusercontent.com/talhabarnar/rosetta-env-check/main/rosetta_env_check.py
python3 rosetta_env_check.py
```

Or install it as a command:

```sh
pipx install git+https://github.com/talhabarnar/rosetta-env-check
rosetta-env-check
```

## Options

| Option | What it does |
|---|---|
| `--path DIR` | Also scan this folder. A conda env or venv folder is recognised as one. Repeatable. |
| `--only conda\|python\|r\|homebrew` | Limit the scan. Repeatable. |
| `--verbose` | List every package and file. |
| `--json` | Machine-readable output. |
| `--offline` | Don't download Bioconda (BioArm) data. |
| `--fail-on-intel` | Exit with status 1 if anything Intel-only is found (for scripts and CI). |
| `--no-color` | Plain output. |

## Where it looks

By default it scans only the usual install locations, so macOS does not ask for access to Documents, Desktop or Downloads: `~/miniforge3`, `~/miniconda3`, `~/anaconda3`, `~/mambaforge`, `~/micromamba` and their `envs/`, environments listed in `~/.conda/environments.txt`, `~/.virtualenvs`, `~/.venvs`, `~/venvs`, pipx and Poetry folders, `~/.pyenv/versions`, `~/Library/Python` (pip `--user`), `/Library/Frameworks/Python.framework`, Homebrew's `lib/python3.*/site-packages`, `~/Library/R`, `/Library/Frameworks/R.framework` and `/usr/local/Cellar`. Use `--path` for anything else, such as a project's `.venv`.

## How it decides

It reads the Mach-O header of each binary (the first few bytes of the file) and lists the CPU architectures inside. A file with an `arm64` slice is native or universal; a file with only `x86_64`/`i386` is Intel-only and needs Rosetta. For conda environments it also reads `conda-meta/` to see which packages were installed for `osx-64`. An environment is **INTEL** if its interpreter or all of its binaries are Intel-only, **MIXED** if some are, and **OK** if none are.

The suggestions are hints, not guarantees: a native build can exist and still behave differently, and a package's dependencies may pin versions that have no ARM build. Always test the rebuilt environment before deleting the old one.

## Privacy and safety

rosetta-env-check only reads files. It never modifies, moves or deletes anything, and the rebuild steps are printed for you to run yourself. The only network request is to download the public BioArm data file (skip it with `--offline`); nothing about your machine is sent anywhere.

## Disclaimer

This is an informational tool. Results are produced automatically and may be incomplete or wrong; it is not a guarantee that any environment will or won't work on a future version of macOS. Following any suggestion, including rebuilding environments, is entirely at your own risk; back up anything important first. The authors and contributors accept no responsibility for any damage, data loss or other problems resulting from its use.

## License

MIT. The software is provided "as is", without warranty of any kind; see [LICENSE](LICENSE) for the full terms, including the limitation of liability.
