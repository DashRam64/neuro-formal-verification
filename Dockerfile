# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

FROM python:3.12-bookworm

RUN test "$(dpkg --print-architecture)" = amd64 \
    && apt-get update -qq \
    && apt-get install -y --no-install-recommends ca-certificates curl git gh unzip zstd \
       libicu72 libssl3 libgssapi-krb5-2 \
    && rm -rf /var/lib/apt/lists/*

RUN curl --fail --location --silent --show-error \
      https://github.com/dafny-lang/dafny/releases/download/v4.11.0/dafny-4.11.0-x64-ubuntu-22.04.zip \
      --output /tmp/dafny.zip \
    && echo "a46a9ff7cdd720f7955854c78e95df13f4cfe6b80691b05f8654fe19e8267179  /tmp/dafny.zip" \
       | sha256sum --check \
    && unzip -q /tmp/dafny.zip -d /opt/nfv-verifier \
    && rm /tmp/dafny.zip \
    && ln -s "$(find /opt/nfv-verifier/dafny -type f -name z3-4.12.1 -print -quit)" /usr/local/bin/nfv-z3

RUN curl --fail --location --silent --show-error \
      https://github.com/leanprover/lean4/releases/download/v4.19.0/lean-4.19.0-linux.tar.zst \
      --output /tmp/lean.tar.zst \
    && echo "6fe3ce97a58f44e2b3567d455b994eacec5bfe9ae7774f2a573444480ba813fe  /tmp/lean.tar.zst" \
       | sha256sum --check \
    && tar --zstd -xf /tmp/lean.tar.zst -C /opt/nfv-verifier \
    && rm /tmp/lean.tar.zst

ENV NFV_DAFNY_PATH=/opt/nfv-verifier/dafny/dafny \
    NFV_Z3_PATH=/usr/local/bin/nfv-z3 \
    NFV_LEAN_PATH=/opt/nfv-verifier/lean-4.19.0-linux/bin/lean \
    PYTHONUNBUFFERED=1

RUN "$NFV_LEAN_PATH" --version \
    && printf 'import Std\nexample : (2 : Nat) + 2 = 4 := by decide\n' | "$NFV_LEAN_PATH" --stdin

WORKDIR /opt/nfv
COPY pyproject.toml README.md LICENSE LICENSE.TXT NOTICE.txt PRIVACY ./
COPY nfv/ ./nfv/
COPY workflow/pyproject.toml workflow/README.md workflow/LICENSE ./workflow/
COPY workflow/src/ ./workflow/src/
COPY workflow/licenses/ ./workflow/licenses/
COPY paper/DATA_LICENSE.md paper/DATA_PROVENANCE.md ./paper/
COPY paper/licenses/ ./paper/licenses/
RUN python -m pip install --no-cache-dir ".[inference]" "./workflow[local]" \
    && python -c "from copilot import CopilotClient; import subprocess; subprocess.run([CopilotClient()._connection.path, '--version'], check=True)" \
    && python -m nfv.shared.config \
    && python -c "from nfv_workflow.local import preflight; preflight('dafny'); preflight('lean')" \
    && test ! -e .git && test ! -e paper/data && test ! -e paper/results \
    && test ! -e workflow/tests && test ! -e .env \
    && nfv-workflow local --help

WORKDIR /run/nfv
ENTRYPOINT ["nfv-workflow"]
CMD ["local", "--help"]
