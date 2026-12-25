.PHONY: test check-upstream prepare build board-only verify clean

LOCK_FILE ?= upstream.lock.json
WORKDIR ?= build/istoreos
OTA_URL_BASE ?=

test:
	python3 -m unittest discover -s tests -p 'test_*.py' -v

check-upstream:
	python3 tools/check_upstream.py --lock $(LOCK_FILE)

prepare:
	./scripts/prepare-source.sh --lock $(LOCK_FILE) --workdir $(WORKDIR)
	./scripts/apply.sh --workdir $(WORKDIR) $(if $(OTA_URL_BASE),--ota-url-base $(OTA_URL_BASE))

board-only: prepare
	./scripts/build-firmware.sh --workdir $(WORKDIR) --lock $(LOCK_FILE) --board-only

build: prepare
	./scripts/build-firmware.sh --workdir $(WORKDIR) --lock $(LOCK_FILE)

verify:
	python3 tools/verify_image.py --workdir $(WORKDIR) --dist dist

clean:
	rm -rf build dist
