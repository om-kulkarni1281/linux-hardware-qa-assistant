.PHONY: install test e2e run demo selftest
install:
	pip install -r requirements.txt -r requirements-dev.txt
test:
	python -m pytest -q
e2e:
	bash tests/e2e/run_e2e.sh
run:
	python -m hwassist serve
demo:
	python -m hwassist serve --demo
selftest:
	python -m hwassist --selftest
