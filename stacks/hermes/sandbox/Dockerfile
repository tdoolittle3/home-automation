# Hermes code sandbox + numeric Python for the world-builder's code mode
# (docs/world.md "Code mode", docs/hermes.md "World builder").
#
# With terminal.backend: docker, every command the agent runs executes in a
# sandbox container Hermes starts from `terminal.docker_image` (default
# nousresearch/hermes-sandbox:desktop: hermes-agent hermes_cli/config_defaults.py
# DEFAULT_SANDBOX_IMAGE at the pinned ref). That image has Python 3.13 but no
# numpy / scikit-image, which the worldgen library uses for fine blob meshes
# (marching cubes) and fast sampling. This is the same image plus those, and
# nothing else: no Hermes code lives here, the gateway shells in.
#
# The library falls back to pure Python without them (coarser, slower), so
# this image is an upgrade, not a requirement.
#
# Built locally on ladybird like hermes-agent (no registry; renovate.json
# disables lookups for the name):
#   cd /opt/stacks/hermes && docker build -t hermes-sandbox-world:latest sandbox/
# then set terminal.docker_image: hermes-sandbox-world:latest in data/config.yaml
# and restart the gateway (docs/hermes.md has the exact steps).
#
# Base pin: the release tag plus its multi-arch index digest, captured from
# Docker Hub 2026-11-29 (v0.23.5-desktop == desktop that day). To bump: pick
# the new vX.Y.Z-desktop tag, read its digest with
#   docker buildx imagetools inspect nousresearch/hermes-sandbox:<tag> | grep Digest
# (or the Docker Hub tag page), update both here, rebuild. The Dockerfile
# manager is off in renovate.json, so nobody proposes this for you.
FROM nousresearch/hermes-sandbox:v0.23.5-desktop@sha256:bac3bbfb231bdadcf8bcb2f43a2950ed4d884849d130816b87d8df16c40c7b58

# Pinned: numpy + scikit-image (marching cubes) + manifold3d (object mode's
# carving, worldgen/objects.py); scipy is scikit-image's own
# dependency, pinned here so a rebuild gets the same stack. ~200 MB of wheels.
# The smoke test fails the build if the import the library needs is broken.
RUN pip install --no-cache-dir numpy==2.5.5 scipy==1.18.1 scikit-image==0.26.0 manifold3d==4.0.0 && \
    python3 -c "import numpy, manifold3d; from skimage.measure import marching_cubes; print('numpy', numpy.__version__)"
