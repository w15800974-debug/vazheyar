PREFIX ?= /usr
DESTDIR ?=

.PHONY: install test clean

install:
	install -d "$(DESTDIR)$(PREFIX)/bin"
	install -m 0755 bin/vazheyar "$(DESTDIR)$(PREFIX)/bin/vazheyar"

	install -d "$(DESTDIR)$(PREFIX)/share/vazheyar/vazheyar/ui"
	install -m 0644 src/vazheyar/*.py "$(DESTDIR)$(PREFIX)/share/vazheyar/vazheyar/"
	install -m 0644 src/vazheyar/ui/*.py "$(DESTDIR)$(PREFIX)/share/vazheyar/vazheyar/ui/"

	install -d "$(DESTDIR)$(PREFIX)/share/applications"
	install -m 0644 data/org.vazheyar.App.desktop "$(DESTDIR)$(PREFIX)/share/applications/org.vazheyar.App.desktop"

	install -d "$(DESTDIR)/etc/xdg/autostart"
	install -m 0644 data/org.vazheyar.App-autostart.desktop "$(DESTDIR)/etc/xdg/autostart/org.vazheyar.App.desktop"

	install -d "$(DESTDIR)$(PREFIX)/share/metainfo"
	install -m 0644 data/org.vazheyar.App.metainfo.xml "$(DESTDIR)$(PREFIX)/share/metainfo/org.vazheyar.App.metainfo.xml"

	install -d "$(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps"
	install -m 0644 data/icons/hicolor/scalable/apps/org.vazheyar.App.svg "$(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps/org.vazheyar.App.svg"

	install -d "$(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/status"
	install -m 0644 data/icons/hicolor/scalable/status/vazheyar-symbolic.svg "$(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/status/vazheyar-symbolic.svg"

test:
	PYTHONPATH=src python3 -m unittest discover -s tests -v

clean:
	rm -rf dist build *.egg-info .pytest_cache
	find . -name '__pycache__' -type d -exec rm -rf {} +
