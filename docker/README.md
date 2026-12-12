# Sandbox images

The code runner starts every student run in a throwaway container. These three images are what those containers are made
from. They have a fixed set of common packages **baked in**, so a question whose starter imports `requests`, `pandas`,
`lodash` or `<sqlite3.h>` can run. Runs stay `--network none`: nothing is ever installed (or downloaded) at run time.

| Image | Dockerfile | Used by | Size on disk |
|---|---|---|---|
| `skillverify/python:1` | `python.Dockerfile` (`python:3.12-slim`) | Python, SQL | about 920 MB |
| `skillverify/node:1` | `node.Dockerfile` (`node:22-alpine`) | JavaScript | about 300 MB |
| `skillverify/gcc:1` | `gcc.Dockerfile` (`gcc:14`) | C, C++ | about 2.4 GB (the `gcc:14` base alone is 2.2 GB) |

Java is not part of this step: it keeps the plain `eclipse-temurin:21-jdk-alpine` image (`docker pull eclipse-temurin:21-jdk-alpine`).

## What is installed

* **Python** (`python-requirements.txt`, pinned; `python-constraints.txt` pins everything those packages pull in):
  requests, PyYAML, Flask, Flask-Cors, Flask-SocketIO, python-socketio, FastAPI, pydantic, httpx, SQLAlchemy, pymongo,
  mongomock, numpy, pandas, scikit-learn, scipy, matplotlib, pytest, beautifulsoup4, python-dateutil, Jinja2, click, tqdm.
  Environment for a read-only root filesystem: `HOME=/tmp`, `MPLCONFIGDIR=/tmp/mpl`, `MPLBACKEND=Agg`,
  `PYTHONDONTWRITEBYTECODE=1`, `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1`.
* **Node** (`node-packages.json`, pinned, installed in `/opt/sandbox/node_modules`): lodash, express, axios, uuid, dayjs,
  moment, validator, cors, jsdom. `dom-prelude.cjs` is copied to `/opt/sandbox/dom-prelude.cjs`; browser code runs with
  `node -r /opt/sandbox/dom-prelude.cjs -`. The runner starts Node in `/opt/sandbox` so `require` and `import` both find the packages.
* **GCC** (`gcc.Dockerfile`): libsqlite3-dev, nlohmann-json3-dev, libboost-dev (headers only), zlib1g-dev, libssl-dev.
  The compile step links `-lsqlite3 -lz -lssl -lcrypto -lm -lpthread`.

The exact versions are in `docs/API.md` ("Sandbox images and packages"). The allowlists in `api/runnable.py`
(`PYTHON_PACKAGES`, `NODE_PACKAGES`, the header lists) must match these files; `tests/test_api_packages.py` checks that.

## Build

Needs Docker running and an internet connection (the build downloads base images and packages). From anywhere:

```
docker\build-images.bat          (Windows)
sh docker/build-images.sh        (macOS, Linux, Git Bash)
```

It builds the three images with the tags above and prints each tag and size at the end. A first build takes a few minutes
(the downloads); with warm caches about two minutes.

## Rebuild after editing a list

1. Edit `python-requirements.txt` (exact `==` versions), `node-packages.json` (exact versions) or `gcc.Dockerfile`.
   For Python, also update `python-constraints.txt` (`pip freeze` inside the new image gives the full list).
2. Update the matching constant in `api/runnable.py` (`PYTHON_PACKAGES`, `NODE_PACKAGES` or the header lists) and the
   tables in `docs/API.md`. The tests fail if the file and the constant disagree.
3. Run the build script again. Keep the tag (`:1`) to replace the image, or change the tag in the scripts AND in the
   `SANDBOX_IMAGE_*` defaults (`api/runner.py`, `.env.example`) together.
4. Optional, with Docker running: `SKILLVERIFY_DOCKER_TESTS=1 python -m pytest tests/test_api_docker_real.py -s`.

## Lists of everything installed (generated)

The "can this run?" check allows every module that is really installed in the image, dependencies included (`urllib3`
comes with `requests`, `qs` and `debug` with `express`). The truth comes from the image, not from a typed list:

* `python-import-names.txt` is made by `list-python-modules.py` (`importlib.metadata.packages_distributions()`), run inside the image.
* `node-package-names.txt` is made by `list-node-packages.js` (the folders of `/opt/sandbox/node_modules`, scoped packages as `@x/y`).

**Regenerate both after every image rebuild** (the committed files start with a `# Generated file` header, keep it). From the
`docker` folder, with the images built (on Windows replace `$PWD` by the full path, e.g. `C:\path\to\repo\docker`):

```
docker run --rm --network none -v "$PWD:/w:ro" skillverify/python:1 python /w/list-python-modules.py
docker run --rm --network none -v "$PWD:/w:ro" -w /opt/sandbox skillverify/node:1 node /w/list-node-packages.js
```

Names a project almost always has of its own (`test`, `tests`, `util`, `utils`, `main`, `app`, `config`, `models`,
`solution`, ...) are never allowed: the Python script leaves them out of the file, and a project-local import is not something the sandbox has.

## If an image is not built

That language is reported as unavailable (`image_missing`; `GET /api/health` shows a `hint`). Nothing falls back to a plain
image. Run the build script.

## No network at run time

Code that tries the network fails with the normal error, for example `requests.get("http://example.com")` raises
`requests.exceptions.ConnectionError` (quickly: it does not hang). That is expected and by design.

## Hosted runners

A future hosted runner (Judge0, E2B) will build its own templates from these same Dockerfiles and lists. Nothing is built for
them now.
