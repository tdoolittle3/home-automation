# worldgen-runner -- runs the agent's world generator scripts for
# worldsmith's build_from_code (docs/world.md "Code mode: build_from_code").
# Built in place by compose, like the rest of this stack.
#
# Python + the numeric stack the worldgen toolkit uses (marching cubes, fast
# sampling), pinned to the SAME versions as the Hermes code sandbox
# (stacks/hermes/sandbox/Dockerfile) so a script behaves the same in both.
# The toolkit itself is NOT copied in: compose mounts the live skill's
# scripts/worldgen read-only, so a converge that updates the skill updates
# what runs here without a rebuild. Nothing else from the repo is in this
# image -- in particular not the reference recipes.
FROM python:3.12-slim

RUN pip install --no-cache-dir numpy==2.5.5 scipy==1.18.1 scikit-image==0.26.0 manifold3d==4.0.0 && \
    python3 -c "import numpy, manifold3d; from skimage.measure import marching_cubes; print('numpy', numpy.__version__)"

WORKDIR /app
COPY runner.py ./

# A uid of its own (not 1000 = ladybird's admin user, not root): the runner
# needs no host files, and kill_strays() kills every process of this uid
# but the server after each job.
USER 10001:10001
ENV PORT=8773 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 RUNNER_KILL_STRAYS=1 \
    RUNNER_JOBS_DIR=/tmp
EXPOSE 8773
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8773/health', timeout=4)" || exit 1
CMD ["python", "runner.py"]
