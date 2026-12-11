# Trivy Rego ignore-policy (wired in by .github/actions/trivy-scan-image). Gate on the
# OS packages, which this image upgrades, and the jars it adds under opt/hive/auxlib/.
# The other jars are Apache's Hive and Hadoop builds, which Scout can't patch here.
package trivy

default ignore = false

ignore {
	path := object.get(input, "PkgPath", "")
	path != ""
	not startswith(path, "opt/hive/auxlib/")
}
