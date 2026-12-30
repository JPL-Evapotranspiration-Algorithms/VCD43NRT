# Define the package name, environment name, and Python version
PACKAGE_NAME = VCD43NRT
MODULE_NAME = $(subst -,_,$(PACKAGE_NAME))
ENVIRONMENT_NAME = $(PACKAGE_NAME)
PYTHON_VERSION = $(if $(PYTHON),$(PYTHON),3.14)

# Allow passing extra flags via command line: make <target> ARGS="-k test_name"
ARGS ?=

# Include a Makefile.local to override things, if found
-include Makefile.local

.PHONY: clean rust-clean rust-build rust-rebuild test smoke-test \
        build wheel sdist twine-upload dist \
        install-package install uninstall reinstall wheel-test \
        environment remove-environment colima-start colima-reset \
        docker-build docker-build-environment docker-build-installation docker-interactive docker-remove \
        repomix generate-history show-issues

# --- Cleaning and Maintenance ---

clean: rust-clean
	@echo "Cleaning up build artifacts..."
	rm -rf *.o *.out *.log
	rm -rf build/
	rm -rf dist/
	rm -rf *.egg-info
	rm -rf .pytest_cache
	rm -rf htmlcov/ .coverage
	find . -type d -name "__pycache__" -exec rm -rf {} +
	find . -type f -name "*.py[co]" -delete

rust-clean:
	@echo "Cleaning Rust build artifacts..."
	rm -rf rust/target/
	rm -f $(MODULE_NAME)/_brdf_rust*.so $(MODULE_NAME)/_brdf_rust*.pyd

rust-build:
	@echo "Building and installing the Rust extension and dev dependencies..."
	python -m maturin develop --manifest-path rust/Cargo.toml --extras dev

rust-rebuild:
	$(MAKE) rust-clean
	$(MAKE) rust-build

# --- Testing ---

test: rust-build
	@echo "Running tests..."
	cargo fmt --manifest-path rust/Cargo.toml -- --check
	cargo test --locked --manifest-path rust/Cargo.toml
	PYTHONPATH=. pytest -vv -p no:warnings $(ARGS)

smoke-test:
	@echo "Running smoke tests..."
	PYTHONPATH=. python -I -m $(MODULE_NAME).smoke_test

# --- Package Management ---

wheel:
	python -m build --wheel

sdist:
	python -m build --sdist

build:
	@echo "Building package..."
	python -m build

twine-upload:
	@echo "Uploading package to PyPI..."
	twine upload dist/*

dist:
	$(MAKE) clean
	$(MAKE) build
	$(MAKE) twine-upload

install-package: rust-build
	@echo "Development package and Rust extension installed."

install: install-package
	@echo "Package installed; source builds require a Rust toolchain."

uninstall:
	@echo "Uninstalling $(PACKAGE_NAME)..."
	pip uninstall -y $(PACKAGE_NAME)

reinstall: uninstall install
	@echo "Package reinstalled."

wheel-test:
	@echo "Building release wheel and running isolated smoke test..."
	rm -rf dist/
	python -m maturin build --release --manifest-path rust/Cargo.toml --out dist
	python -m venv /tmp/vcd43nrt_wheel_verify
	/tmp/vcd43nrt_wheel_verify/bin/pip install --upgrade pip
	/tmp/vcd43nrt_wheel_verify/bin/pip install dist/*.whl
	cd /tmp && /tmp/vcd43nrt_wheel_verify/bin/python -I -m $(MODULE_NAME).smoke_test
	rm -rf /tmp/vcd43nrt_wheel_verify

# --- Environment Management ---

environment:
	@echo "Creating mamba environment: $(ENVIRONMENT_NAME)..."
	mamba create -y -n $(ENVIRONMENT_NAME) -c conda-forge python=$(PYTHON_VERSION) pip "setuptools<81" rust maturin

remove-environment:
	@echo "Removing mamba environment: $(ENVIRONMENT_NAME)..."
	mamba env remove -y -n $(ENVIRONMENT_NAME)

# --- Docker & Colima ---

colima-start:
	@echo "Starting Colima..."
	colima start --vm-type=vz --vz-rosetta=true --cpu 6 --memory 16 --disk 100

colima-reset:
	@echo "Resetting Colima VM..."
	colima delete -f
	colima start --vm-type=vz --vz-rosetta=true --cpu 6 --memory 16 --disk 100

docker-build:
	@echo "Building Docker image: $(DOCKER_IMAGE_NAME):latest..."
	docker build -t $(DOCKER_IMAGE_NAME):latest .

docker-build-environment:
	@echo "Building Docker environment target..."
	docker build --target environment -t $(DOCKER_IMAGE_NAME):latest .

docker-build-installation:
	@echo "Building Docker installation target..."
	docker build --target installation -t $(DOCKER_IMAGE_NAME):latest .

docker-interactive:
	@echo "Starting interactive Docker session..."
	docker run -it $(DOCKER_IMAGE_NAME) fish

docker-remove:
	@echo "Removing Docker image: $(DOCKER_IMAGE_NAME)..."
	docker rmi -f $(DOCKER_IMAGE_NAME)

# --- Repo Utilities ---

repomix:
	npx repomix -o $(PACKAGE_NAME)-repomix.xml --include "README.md,VCD43NRT/**,rust/**,tests/**,examples/**,scripts/**,Makefile,pyproject.toml,Cargo.toml" --ignore "**/*.lock,**/*.txt,*-repomix*.xml" --copy

generate-history:
	fish -c ' \
		git fetch --tags --quiet; \
		set first_commit (git rev-list --max-parents=0 HEAD | head -n 1); \
		set releases (gh release list --limit 1000 --json tagName,createdAt --jq "sort_by(.createdAt) | .[].tagName"); \
		begin; \
			echo "========================================"; \
			echo "REPOSITORY RELEASE TIMELINE"; \
			echo "========================================"; \
			gh release list --limit 1000; \
			echo ""; \
			if test (count $$releases) -ge 1; \
				set first_rel $$releases[1]; \
				echo "========================================"; \
				echo "INITIAL COMMIT ($$first_commit) -> FIRST RELEASE ($$first_rel)"; \
				echo "========================================"; \
				git log --reverse --stat -p $$first_rel -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
				echo ""; \
			end; \
			if test (count $$releases) -ge 2; \
				for i in (seq 2 (count $$releases)); \
					set prev_idx (math $$i - 1); \
					set prev $$releases[$$prev_idx]; \
					set curr $$releases[$$i]; \
					echo "========================================"; \
					echo "RELEASE COMMIT HISTORY: $$prev -> $$curr"; \
					echo "========================================"; \
					git log --reverse --stat -p $$prev..$$curr -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
					echo ""; \
				end; \
			end; \
			if test (count $$releases) -ge 1; \
				set latest_rel $$releases[-1]; \
				echo "========================================"; \
				echo "LATEST RELEASE ($$latest_rel) -> CURRENT WORKING TREE (HEAD + UNCOMMITTED)"; \
				echo "========================================"; \
				git log --reverse --stat -p $$latest_rel..HEAD -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
				echo ""; \
				git status -s -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
				echo ""; \
				git diff HEAD -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
			else; \
				echo "========================================"; \
				echo "INITIAL COMMIT ($$first_commit) -> CURRENT WORKING TREE"; \
				echo "========================================"; \
				git log --reverse --stat -p -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
				echo ""; \
				git status -s -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
				echo ""; \
				git diff HEAD -- "*.py" "rust/src/*.rs" "rust/Cargo.toml" "pyproject.toml"; \
			end; \
		end > release_diffs.patch; \
	'

show-issues:
	gh issue list --state open --json number,title,body --template '{{range .}}## #{{.number}}: {{.title}}{{"\n\n"}}{{.body}}{{"\n\n---\n\n"}}{{end}}'