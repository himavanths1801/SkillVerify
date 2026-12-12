# skillverify/gcc:1 - the C and C++ sandbox image (shared). Libraries are installed at build time; runs have no network.
FROM gcc:14
RUN apt-get update \
    && apt-get install -y --no-install-recommends libsqlite3-dev nlohmann-json3-dev libboost-dev zlib1g-dev libssl-dev \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
