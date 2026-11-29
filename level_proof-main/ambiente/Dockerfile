# Recipe of the LevelProof environment (Docker image "levelproof")
# Build:  docker build -t levelproof ambiente
# (on ARM laptops add:  --platform linux/amd64)

# 1. Linux + Python 3.13.18: official Python image on Docker Hub
FROM python:3.13.18-slim

# 2. Tools to open .Z and .xz compressed files (official Debian archive)
RUN apt-get update \
 && apt-get install -y --no-install-recommends ncompress xz-utils curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# 3. CRX2RNX from the official GSI site (Japan), Linux 64 bit version
ADD https://terras.gsi.go.jp/ja/crx2rnx/RNXCMP_4.2.0_Linux_gcc_64bit.tar.gz /tmp/rnxcmp.tar.gz
RUN mkdir -p /opt/exe /tmp/rnxcmp \
 && tar -xzf /tmp/rnxcmp.tar.gz -C /tmp/rnxcmp \
 && find /tmp/rnxcmp -type f -iname crx2rnx -exec cp {} /opt/exe/CRX2RNX \; \
 && chmod 755 /opt/exe/CRX2RNX \
 && rm -rf /tmp/rnxcmp /tmp/rnxcmp.tar.gz

# 4. Python libraries from PyPI, all versions fixed by vincoli.txt
ENV PIP_ROOT_USER_ACTION=ignore
COPY vincoli.txt /tmp/vincoli.txt
RUN pip install --no-cache-dir -c /tmp/vincoli.txt gnssrefl==4.3.0 streamlit==1.67.0 plotly==7.1.0

# 5. User without administrator rights
RUN useradd --create-home lavoro
RUN pip install --no-cache-dir -c /tmp/vincoli.txt h5py==3.16.0
USER lavoro

# 6. Where gnssrefl looks for programs, orbits and results
ENV EXE=/opt/exe \
    ORBITS=/cassini/dati/orbits \
    REFL_CODE=/cassini/dati/refl_code
WORKDIR /cassini/codice-prova
