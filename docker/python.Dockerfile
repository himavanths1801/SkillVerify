# skillverify/python:1 - the Python (and SQL) sandbox image. Packages are installed at build time; runs have no network.
FROM python:3.12-slim
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY python-requirements.txt /tmp/requirements.txt
COPY python-constraints.txt /tmp/constraints.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt -c /tmp/constraints.txt && rm -f /tmp/requirements.txt /tmp/constraints.txt
# A read-only root filesystem: everything a library wants to write goes to /tmp (a tmpfs at run time).
ENV HOME=/tmp MPLCONFIGDIR=/tmp/mpl MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1 \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
WORKDIR /tmp
