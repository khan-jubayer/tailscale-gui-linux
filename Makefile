PREFIX ?= /usr/local
DESTDIR ?=
APP_ID = io.github.khan_jubayer.TailscaleGui

.PHONY: run demo test lint validate check install uninstall

run:            ## run from the checkout
	./bin/tailscale-gui

demo:           ## run with a made-up tailnet (changes nothing)
	TAILSCALE_GUI_DEMO=1 ./bin/tailscale-gui

test:
	python3 -m unittest discover -s tests -v

lint:
	python3 -m compileall -q src bin tools
	sh -n install.sh

validate:
	mkdir -p build
	sed 's|@BINDIR@|/usr/bin|' data/$(APP_ID).desktop.in > build/$(APP_ID).desktop
	desktop-file-validate build/$(APP_ID).desktop
	appstreamcli validate --no-net data/$(APP_ID).metainfo.xml

check: lint test validate

install:
	./install.sh --skip-checks --prefix "$(PREFIX)" --destdir "$(DESTDIR)"

uninstall:
	./install.sh --uninstall --prefix "$(PREFIX)" --destdir "$(DESTDIR)"
