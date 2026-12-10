FROM debian:bookworm-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates fonts-dejavu-core git openssh-client python3 python3-pil tesseract-ocr tesseract-ocr-eng \
    xvfb xdotool x11-utils libxcb1 libxcb-xkb1 libxcb-randr0 libxcb-render0 libxcb-shape0 \
    libxcb-xfixes0 libxcb-xinput0 libxkbcommon0 libxkbcommon-x11-0 libfontconfig1 libvulkan1 \
    mesa-vulkan-drivers && rm -rf /var/lib/apt/lists/*
ENV PATH=/opt/herdr:/usr/local/bin:/usr/bin:/bin
COPY test_director_desktop.py /tests/
ENTRYPOINT ["python3","-B","-m","unittest","discover","-s","/tests"]
