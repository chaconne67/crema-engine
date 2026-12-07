"""Check Crema's file and feature inventories against Git and export rules, and the old names left.

`--write-legacy-names` first lowers the limits in LEGACY_NAMES.tsv to the counts now and drops names gone.
"""

from datetime import date
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "KREMA_CHANGES.tsv"
FEATURES = ROOT / "KREMA_FEATURES.tsv"
ATTRIBUTES = ROOT / ".gitattributes"
HEADER = "path\tkind\twhat\twhy\tbasis\tfeatures\tnon_feature_reason"
FEATURE_HEADER = "id\tname\tkind\tbehavior\twhy\tbasis\ttests\tinspect\tverify\tstatus"
BASE_REFS = ("refs/heads/hermes-upstream", "refs/remotes/origin/hermes-upstream")
KINDS = {"M": "modified", "A": "added"}
EXCLUDED = "싣지 않는 기능"
FEATURE_KINDS = {"더한 기능", "고친 기능", EXCLUDED}
FEATURE_STATUSES = {"온전히 있다", "일부만 있다", "없다"}
NON_FEATURE = "non-feature"
EMPTY = "-"
EXPORT_LABEL = "# crema-feature "
# The first field is a pattern, possibly C-quoted by Git. Only later fields are attributes.
ATTRIBUTE_RULE = re.compile(r'(?:"(?:[^"\\]|\\.)*"|\S+)\s+(.+)')
# Old product names (Crema and the names made from it) left here. LEGACY_NAMES.tsv lists every one; a name not
# on it fails, and so does a bare name (Crema, crema, CREMA) found more often than its limit: new code and text
# say Krema, Jabis or Krema Local. Names leave the list as they are renamed (controlroom
# crema/docs/Krema-이름-체계-정리-계획-2026-11-29.md 3절 '옛 이름 목록'). 크레마 is how Krema is written in Korean too.
LEGACY = ROOT / "LEGACY_NAMES.tsv"
LEGACY_HEADER = "old\twhat\tnew\tremove_by\tlimit"
OLD_NAME = re.compile(r"[A-Za-z0-9_-]*crema[A-Za-z0-9_-]*", re.IGNORECASE)
BARE_NAME = re.compile(r"crema", re.IGNORECASE)
UNLIMITED = "-"
# This check and its test spell the old names on purpose.
LEGACY_OWN = {LEGACY.name, "scripts/check_krema_changes.py", "tests/test_legacy_names.py"}
# A Git repository kept in the folder (a bare *.git) is not this one's text.
NESTED_REPOSITORY = re.compile(r"(?:^|/)[^/]+\.git/")


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, check=True,
    ).stdout


def baseline():
    for ref in BASE_REFS:
        try:
            git("show-ref", "--verify", "--quiet", ref)
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
        else:
            return ref
    raise ValueError("Hermes baseline branch missing (tried hermes-upstream and origin/hermes-upstream)")


def git_changes():
    raw = git("diff", "--name-status", "--no-renames", "-z", baseline(), "HEAD")
    tokens = iter(raw.decode("utf-8").removesuffix("\0").split("\0") if raw else ())
    expected = {}
    counts = dict.fromkeys(("M", "A", "D"), 0)
    deleted = []
    for status, path in zip(tokens, tokens, strict=True):
        if status in counts:
            counts[status] += 1
        if status in KINDS:
            expected[path] = KINDS[status]
        elif status == "D":
            deleted.append(path)
    return expected, counts, deleted


def table_rows(path, expected_header, errors):
    content = path.read_bytes().decode("utf-8")
    header, _, body = content.partition("\n")
    if header != expected_header:
        errors.append(f"{path.name}:1: expected header {expected_header!r}")
    if not content.endswith("\n"):
        errors.append(f"{path.name}: expected an LF at the end of the file")

    field_count = expected_header.count("\t") + 1
    for number, line in enumerate(body.removesuffix("\n").split("\n") if body else (), 2):
        fields = line.split("\t")
        location = f"{path.name}:{number} ({fields[0]!r})"
        if len(fields) != field_count or "\r" in line or not all(field.strip() for field in fields):
            errors.append(f"{location}: expected {field_count} nonempty tab-separated fields with LF line endings")
            continue
        yield location, fields


def check_list(expected, features, errors):
    paths = set()
    linked = set()
    previous = None
    unknown = 0
    for location, (path, kind, _, why, _, members, reason) in table_rows(LIST, HEADER, errors):
        if path in paths:
            errors.append(f"{location}: duplicate path")
        if previous is not None and path < previous:
            errors.append(f"{location}: path sorts before {previous!r}")
        if path not in expected:
            errors.append(f"{location}: path is not added or modified in Git")
        elif kind != expected[path]:
            errors.append(f"{location}: kind is {kind!r}, expected {expected[path]!r}")
        paths.add(path)
        previous = path
        unknown += why == "까닭 미확인"
        if members == NON_FEATURE:
            if reason == EMPTY:
                errors.append(f"{location}: non-feature requires a reason")
            continue
        ids = members.split(",")
        if reason != EMPTY or len(set(ids)) != len(ids):
            errors.append(f"{location}: feature links must be unique and use '-' for non_feature_reason")
        for feature_id in ids:
            if feature_id not in features:
                errors.append(f"{location}: unknown feature {feature_id!r}")
            elif path in expected:
                linked.add(feature_id)

    errors.extend(f"{LIST.name}: {path!r} missing from list (Git kind {expected[path]!r})"
                  for path in sorted(expected.keys() - paths))
    return unknown, linked


def check_features(tracked, errors):
    features = {}
    for location, (feature_id, _, kind, _, _, _, tests, inspect, _, status) in table_rows(
        FEATURES, FEATURE_HEADER, errors
    ):
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", feature_id) or feature_id == NON_FEATURE:
            errors.append(f"{location}: invalid feature ID")
        if feature_id in features:
            errors.append(f"{location}: duplicate feature ID")
        if kind not in FEATURE_KINDS or status not in FEATURE_STATUSES:
            errors.append(f"{location}: invalid feature kind or status")
        for field, value in (("tests", tests), ("inspect", inspect)):
            if value == EMPTY:
                continue
            for entry in value.split(","):
                path, separator, symbol = entry.partition("::")
                if (field == "tests" and separator) or (separator and not symbol):
                    errors.append(f"{location}: malformed {field} reference {entry!r}")
                if path not in tracked:
                    errors.append(f"{location}: {field} path {path!r} is not in HEAD")
        features[feature_id] = (kind, status)
    return features


def check_exports(features, errors):
    feature_id, reason = "", ""
    linked = set()
    count = 0
    for number, line in enumerate(ATTRIBUTES.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if line.startswith(EXPORT_LABEL):
            feature_id, _, reason = line.removeprefix(EXPORT_LABEL).partition(" ")
            continue
        rule = ATTRIBUTE_RULE.fullmatch(line) if not line.startswith("#") else None
        if rule is None or "export-ignore" not in rule[1].split():
            feature_id, reason = "", ""
            continue
        count += 1
        if feature_id == NON_FEATURE and reason.strip() and reason != EMPTY:
            continue
        if features.get(feature_id, (None, None))[0] != EXCLUDED or reason:
            errors.append(f"{ATTRIBUTES.name}:{number}: export-ignore needs an excluded feature or non-feature reason")
        else:
            linked.add(feature_id)
    return count, linked


def count_old_names(root=ROOT):
    """Each old name in this repository's files, tracked or new and not ignored, with how often and where."""
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, capture_output=True, check=True,
    ).stdout.decode("utf-8").split("\0")
    found = {}
    for name in dict.fromkeys(listing):
        if not name or name in LEGACY_OWN or NESTED_REPOSITORY.search(name):
            continue
        path = Path(root, name)
        # Links and submodules are not text of this repository; a file deleted in the working tree is gone.
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        for match in OLD_NAME.finditer(data.decode("utf-8", errors="replace")):
            count, paths = found.get(match.group(), (0, []))
            if name not in paths:
                paths.append(name)
            found[match.group()] = (count + 1, paths)
    return found


def read_legacy_list(root=ROOT):
    lines = Path(root, LEGACY.name).read_bytes().decode("utf-8").replace("\r\n", "\n").rstrip("\n").split("\n")
    if lines[0] != LEGACY_HEADER:
        raise ValueError(f"{LEGACY.name}: the first line must be {LEGACY_HEADER!r}")
    rows = []
    for number, line in enumerate(lines[1:], 2):
        fields = line.split("\t")
        where = f"{LEGACY.name}:{number}"
        if len(fields) != 5 or not fields[0]:
            raise ValueError(f"{where}: an old name and five columns ({LEGACY_HEADER})")
        old, what, new, remove_by, limit = fields
        if remove_by and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", remove_by):
            raise ValueError(f"{where}: remove_by is YYYY-MM-DD or empty")
        if not (limit.isdigit() if BARE_NAME.fullmatch(old) else limit == UNLIMITED):
            raise ValueError(f"{where}: limit is a number for a bare name ({old}) and {UNLIMITED} for others")
        rows.append((old, what, new, remove_by, None if limit == UNLIMITED else int(limit)))
    return rows


def _sample(paths):
    return ", ".join(paths[:5]) + (f" 외 {len(paths) - 5}곳" if len(paths) > 5 else "")


def legacy_name_problems(root=ROOT, today=None):
    """What fails, one sentence each; empty when the old names are as the list says. `today` is YYYY-MM-DD."""
    today = today or date.today().isoformat()
    found = count_old_names(root)
    rows = read_legacy_list(root)
    listed = {row[0] for row in rows}
    problems = [
        f'새 옛 이름 "{name}" {count}곳({_sample(paths)}): Krema, Jabis, Krema Local 같은 새 이름을 쓰세요.'
        for name, (count, paths) in found.items() if name not in listed
    ]
    write = "python scripts/check_krema_changes.py --write-legacy-names"
    for old, _what, _new, remove_by, limit in rows:
        count, paths = found.get(old, (0, []))
        if count == 0:
            problems.append(f'"{old}"이 더 없습니다: {write} 로 {LEGACY.name}에서 지우세요.')
        elif remove_by and today > remove_by:
            problems.append(f'"{old}"을 {remove_by}까지 없애기로 했는데 {count}곳 남았습니다({_sample(paths)}).')
        elif limit is not None and count > limit:
            problems.append(f'"{old}"이 {limit}곳에서 {count}곳으로 늘었습니다: 바뀐 파일(git status, git diff)에서 '
                            "새로 쓴 곳을 찾아 Krema, Jabis, Krema Local 같은 새 이름으로 쓰세요.")
        elif limit is not None and count < limit:
            problems.append(f'"{old}"이 {limit}곳에서 {count}곳으로 줄었습니다: {write} 로 상한을 낮추세요.')
    return problems


def write_lower_legacy_limits(root=ROOT):
    """Lowers each limit to the count now and drops names no longer here. It never adds a name or raises a limit."""
    found = count_old_names(root)
    lines = [LEGACY_HEADER]
    for old, what, new, remove_by, limit in read_legacy_list(root):
        count = found.get(old, (0, []))[0]
        if count:
            lines.append("\t".join((old, what, new, remove_by, UNLIMITED if limit is None else str(min(limit, count)))))
    Path(root, LEGACY.name).write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def main():
    errors = []
    try:
        if "--write-legacy-names" in sys.argv[1:]:
            write_lower_legacy_limits()
        expected, counts, deleted = git_changes()
        tracked = set(git("ls-tree", "-r", "--name-only", "-z", "HEAD").decode("utf-8").split("\0")[:-1])
        features = check_features(tracked, errors)
        unknown, linked = check_list(expected, features, errors)
        export_count, excluded = check_exports(features, errors)
        errors.extend(f"{path!r}: upstream file deleted" for path in deleted)
        for feature_id, (kind, status) in features.items():
            if kind == EXCLUDED and feature_id not in excluded:
                errors.append(f"{FEATURES.name}: {feature_id!r} has no export-ignore rule")
            elif kind != EXCLUDED and status != "없다" and feature_id not in linked:
                errors.append(f"{FEATURES.name}: {feature_id!r} has no changed file")
        errors.extend(legacy_name_problems())
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", errors="replace").strip()
        errors = [detail or str(error)]
    except (OSError, ValueError) as error:
        errors = [str(error)]

    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1

    print(f"M (modified): {counts['M']}, A (added): {counts['A']}, D (deleted): {counts['D']}")
    print(f"까닭 미확인: {unknown}")
    print(f"기능: {len(features)}, export-ignore: {export_count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
