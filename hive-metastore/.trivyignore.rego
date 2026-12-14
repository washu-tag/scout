# Gate on OS packages and the jars under opt/hive/auxlib/ (docs/internal/ci-security-scanning.md).
package trivy

default ignore = false

ignore {
	path := object.get(input, "PkgPath", "")
	path != ""
	not startswith(path, "opt/hive/auxlib/")
}
