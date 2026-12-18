# The tools a project's own checks need, added to its worker image. Built by scripts/worker-image.py, which stages
# this context: tools/ holds one folder per Terraform version, plugins/ the provider packages the project's lock
# files name, and terraformrc the offline provider configuration. A worker has no network, so every provider
# `terraform init` asks for must already be in the image.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG DEFAULT_TERRAFORM
ARG WORKER_TOOLS
USER root
COPY tools/ /opt/process-tools/
COPY plugins/ /opt/process-tools/terraform-plugins/
COPY cache/ /opt/process-tools/terraform-cache/
COPY terraformrc /etc/process-terraformrc
COPY process-scratch /usr/local/bin/process-scratch
RUN chmod -R a+rX,go-w /opt/process-tools /etc/process-terraformrc /usr/local/bin/process-scratch \
    && ln -sf "/opt/process-tools/terraform/${DEFAULT_TERRAFORM}/terraform" /usr/local/bin/terraform
# `terraform init` links a provider from the cache when the lock file records this platform's checksum for it;
# process-scratch completes the lock files of a scratch copy with the checksums of the packages cached here.
ENV TF_CLI_CONFIG_FILE=/etc/process-terraformrc CHECKPOINT_DISABLE=1 TF_IN_AUTOMATION=1 \
    TF_PLUGIN_CACHE_DIR=/opt/process-tools/terraform-cache
LABEL process.worker-tools=${WORKER_TOOLS}
USER 65534:65534
