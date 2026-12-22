import zipfile

import xnat_frame_location_jar as jar


def test_the_jar_is_the_same_for_every_site_and_build(tmp_path):
    first, second = tmp_path / "a.jar", tmp_path / "b.jar"
    jar.build(first)
    jar.build(second)
    assert first.read_bytes() == second.read_bytes()

    with zipfile.ZipFile(first) as built:
        assert built.namelist()[-1] == jar.ENTRY
        assert "META-INF/resources/templates/screens/header/" in built.namelist()
        page = built.read(jar.ENTRY).decode()
    assert "${server_hostname}" not in page
    assert f"var launchpad = {jar.LAUNCHPAD};" in page
    assert page.startswith("#if($data.request.method == 'GET')\n<script>\n")


def test_check_passes_on_a_fresh_jar_and_names_what_is_stale(tmp_path):
    built, release = tmp_path / "a.jar", tmp_path / "release.yaml"
    jar.build(built)
    release.write_text("checksum/frame-location: '{}'\n".format(jar.digest()))
    assert jar.check(built, release) == []

    release.write_text("checksum/frame-location: 'old'\n")
    with zipfile.ZipFile(built, "w") as stale:
        stale.writestr(jar.ENTRY, "old")
    assert jar.check(built, release) == [
        "{} is stale".format(built),
        "{} lacks checksum/frame-location: '{}'".format(release, jar.digest()),
    ]


def test_the_committed_jar_and_release_checksum_are_current():
    server = jar.SCRIPT.parents[1] / "xnat" / "server"
    assert jar.check(server / "scout-frame-location.jar", server / "release.yaml") == []
