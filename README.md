# Agent Artifact

> **Get the source:** Clone this repository, or download the [original v0.1 source ZIP](agent-artifact-source.zip) for an archived snapshot.

**Make an artifact handoff verifiable before another agent consumes it.**

A dependency-free Python CLI and library for local multi-agent research and software
workflows. Select exactly which files to hand off, record their content hashes,
verify the received files, and compare revisions. No model invocation,
account, network service, file upload, or automatic file discovery.

| Problem | Agent Artifact |
| --- | --- |
| A generated report no longer matches an earlier reviewed revision | SHA-256 manifest and byte-level verification |
| Two agents disagree about the files in a revision | Explicit, canonical list and deterministic manifest ID |
| A revised result supersedes an earlier result | Optional parent ID and added/removed/changed diff |
| An untrusted manifest points outside the selected directory | Strict relative paths; reject symbolic links and nonregular files |

## Quick start

Python 3.10+; run directly from the checkout (no installation required):

```sh
git clone https://github.com/jackey668/agent-artifact.git
cd agent-artifact
```

```sh
python examples/demo.py
python -m agent_artifact create --root examples/demo --label revision-1 notes.txt result.json > manifest.json
python -m agent_artifact verify --root examples/demo manifest.json
python -m agent_artifact diff manifest.json manifest.json
```

Expected demo output:

```text
PASS: exact handoff, corrupted-copy rejection, revision comparison
```

The CLI writes JSON to standard output and errors to standard error. Use a
shell with byte-preserving output redirection on Windows (for instance, modern
PowerShell 7.4+ or Command Prompt).

For an optional installed command, in an environment with a compatible
setuptools build environment, run `python -m pip install .`. The installed
command is `agent-artifact`. There are no runtime dependencies.

### Producer → verifier → revision

1. A producer finishes writing files to a directory they control. It invokes
   `create` with the **explicit** file paths the human has approved for handoff.
   Review the manifest and transfer it with those files using an independently
   trusted channel. Communicate the expected manifest ID independently.
2. The verifier uses a separate local directory and `verify` before
   consuming or running anything. A successful result means that all declared
   files matched the supplied manifest; it does not validate their content,
   claimed results, or author.
3. To create a revision, select the new files and set
   `--parent PREVIOUS_MANIFEST_ID`. Compare the new manifest to its predecessor
   with `diff old.json new.json`. Review `parent_matches` and the changes before
   authorizing additional work.

The command does not automatically copy, execute, or publish any file.

### Library

```python
from agent_artifact.core import create_manifest, verify_manifest, diff_manifests

v1 = create_manifest("examples/demo", ["notes.txt", "result.json"],
                     label="synthetic fixture")
assert verify_manifest("examples/demo", v1)["verified"]
v2 = create_manifest("examples/demo", ["notes.txt", "result.json"],
                     parent=v1["manifest_id"], label="re-reviewed fixture")
assert diff_manifests(v1, v2)["parent_matches"]
```

### CLI exit status

| Code | Meaning |
| --- | --- |
| 0 | Created or compared valid manifests; or every selected file verified |
| 1 | Verification completed, but at least one selected file did not match or could not be read |
| 2 | Bad command, invalid manifest, invalid root, or failed manifest creation |

### Package receipts: archive identity is not member identity

Run `python examples/package_receipts.py` for a self-contained JSON report of
five tiny synthetic ZIP fixtures. It uses the actual `create` and `verify`
CLI twice: once for the exact archive bytes and once for the explicitly
selected member bytes. The expected manifest IDs are held separately from
the received fixtures. The demo checks the exact unique member inventory
separately, because `verify` deliberately ignores undeclared files.

| Fixture | Archive | Selected member bytes | Exact inventory | Encoded mode |
| --- | --- | --- | --- | --- |
| Exact copy | Match | Match | Match | Match |
| Timestamp-only change | Differ | Match | Match | Match |
| Mode-only change (0644 → 0755) | Differ | Match | Match | Differ |
| Changed relay bytes, same displayed version | Differ | Differ | Match | Match |
| Extra undeclared member | Differ | Match | Differ | Match |

Matching member paths and bytes does not establish equivalent installation,
execution, permissions, semantics or author identity. The ZIP in the mode-only
fixture differs even though the member hashes match. The example never applies
archive permissions, executes member content or accepts arbitrary input archives;
it is not a ZIP extractor or a production archive security scanner. Keep trusted
expected receipts independent of the package under review.

## Manifest format (`agent-artifact/v1`)

A manifest contains exactly five fields:

| Field | Meaning |
| --- | --- |
| `schema` | Literal `agent-artifact/v1` |
| `label` | Optional nonblank label or null |
| `parent` | Optional previous manifest ID (64 lowercase hexadecimal characters) or null |
| `files` | Nonempty list of `{path, size, sha256}` records, sorted by path |
| `manifest_id` | SHA-256 of the canonical UTF-8 JSON of the other four fields |

Canonical JSON uses sorted keys, no spaces between separators, Unicode
rather than ASCII escaping, and no NaN values. Manifest JSON on stdout is
pretty-printed for readability and may use Unicode escape sequences; its
parsed canonical payload determines the identity. Paths use forward slash,
Unicode NFC normalization, and lexicographic sort. File sizes count raw bytes.
Timestamps, machine names, absolute paths and permissions are not recorded.

Creation and verification read file bytes without normalizing line endings.
Set ordering and modification times do not affect the identity, although
concurrent changes to a file during reading are rejected where detectable.
The manifest accepts at most 10,000 files and 8 MiB of JSON. Files are hashed
in 1 MiB chunks; there is deliberately no total content-size limit, so the
operator must choose a reasonable workload.

## Trust boundary and limitations

- The root is explicitly chosen by the operator. Paths may not be absolute,
  traverse upward, contain empty or dot components, or use Windows reserved
  separators, device names or streams. Case-folding path and directory
  collisions are rejected, as are non-NFC paths.
- Symbolic links in the root itself or any selected components are rejected.
  POSIX uses descriptor-relative no-follow opens and file identity checks.
  On Windows, parent components are inspected with lstat; the final file
  is opened with a native no-follow handle. Reparse points and directories
  are rejected on the handle, concurrent write/delete sharing is disallowed,
  and metadata is checked on the same opened file before and after hashing.
  Other platforms use lstat and file identity checks. This is **not** a
  security sandbox for adversarial directories: use a trusted parent path
  and a quiescent local directory, and avoid concurrent writers. Hard links,
  mount points, and parent directories outside the selected root are not
  isolated. The manifest is not an atomic multi-file snapshot.
- Undeclared files are ignored by design. The tool does not assert that the
  directory contains only the listed files. No malware/secret inspection,
  cryptographic signature, signer identity or access control is provided.
  A party who modifies both files and manifest can create a new consistent
  manifest. Retain the expected ID through a separately trusted protocol.
- Metadata and relative filenames may themselves reveal sensitive
  information. Review them before handoff. A parent link is a reference, not
  a proof that any prior revision was accepted.
- Integrity is separate from quality: matching bytes do not demonstrate
  accurate experiments, authorized changes, or successful tests. A verifier
  must independently inspect or reproduce the result. Do not execute
  untrusted transferred code just because its digest matches.

## Test

```sh
python -m unittest discover -s tests -v
python examples/demo.py
```

Tests include exact replay, deterministic identity, Unicode paths, malformed and
tampered manifests, traversal/alias rejection, symlink handling, missing and
same-size modified files, changed metadata during read, and actual subprocess
CLI round trips. The configured GitHub Actions matrix covers Python 3.10/3.12
on Linux and Windows; platform-specific symlink/FIFO checks may be skipped
when unavailable. No Windows results are claimed before CI or independent
execution.

## 中文简介

Agent Artifact 是面向多 Agent 本地协作的轻量制品交接工具。生产者选择明确
的实验结果、报告、代码文件并生成 SHA-256 清单；下一位 Agent 在自己的目录
中核对清单及内容，再进行独立审核。修订可指定父清单，并查看新增、删除、内容
更改的文件。由于清单不包含时间戳和机器路径，相同的文件与元数据可以生成相同
的清单标识。工具运行不需要模型、API、联网或第三方 Python 依赖。

注意：哈希一致只能证明文件字节与清单相符，不能证明科研指标真实、作者身份、
模型执行结果或授权。请在受信任且暂时不更新的本地目录操作，独立核对清单标识
并审核内容。

## License and development

MIT. An original AI-assisted implementation prepared for the jackey668
open-source portfolio; no third-party project code incorporated. Synthetic
examples only.
