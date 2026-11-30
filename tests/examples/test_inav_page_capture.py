import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import examples.inav_page_capture.__main__ as cli
import pytest
from examples.inav_page_capture import (
    render_audit,
    render_campaign,
    render_page,
    render_word,
)
from examples.inav_page_capture.__main__ import _report

from um982py.experimental import (
    BeidouLegacySubframe,
    GlonassFdmaString,
    GpsLnavSubframe,
    InavCampaign,
    InavSnapshot,
    InavWord,
    PageWindowAudit,
    WordTiming,
    extract_inav_pages,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

TRACKING_BASE = 0x3C2C00
PAGE_STATE_BASE = 0x3E5B00


def _campaign_of(snapshot: InavSnapshot) -> Callable[..., InavCampaign]:
    """Stand in for a live campaign whose settings were restored."""

    def capture(
        *args: object,
        on_snapshot: Callable[[InavSnapshot], None] | None = None,
        **kwargs: object,
    ) -> InavCampaign:
        if on_snapshot is not None:
            on_snapshot(snapshot)
        restored = SimpleNamespace(restored=True, differences=(), errors=())
        return InavCampaign((snapshot,), restoration=restored)

    return capture


def _snapshot() -> InavSnapshot:
    regions = {
        "tracking": (
            TRACKING_BASE,
            (FIXTURES / "inav-tracking-records.mem").read_bytes(),
        ),
        "page_states": (
            PAGE_STATE_BASE,
            (FIXTURES / "inav-page-states.mem").read_bytes(),
        ),
    }
    return InavSnapshot.from_regions(regions, application_restored=True)


def test_report_lists_pages_and_osnma_counts() -> None:
    report = _report(_snapshot())
    assert report["pages"] == 10
    assert report["pages_with_osnma"] == 3
    assert report["odd_pages"] == 6
    assert sorted(report["prns"]) == [2, 3, 7, 8, 10, 11, 12, 16, 25, 32]
    assert report["application_restored"] is True
    assert "OSNMA" in str(report["interpretation"])


@pytest.mark.parametrize("option", [None, "--native-nav", "--no-native-nav"])
def test_live_report_native_navigation(
    option: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    dest = tmp_path / "nav.json"
    argv = ["inav_page_capture", "--json", str(dest)]
    if option is not None:
        argv.append(option)
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(cli, "capture_inav_campaign", _campaign_of(_snapshot()))
    gps = GpsLnavSubframe(26, 1, 3, 577038, (0x22C18D0D,), (0x8B0634,))
    glonass = GlonassFdmaString(65, 34, 11, 0x0B7EDAA35FFFFDD9EFD682)
    monkeypatch.setattr(cli, "extract_native_nav", lambda regions: ((gps,), (glonass,)))
    beidou = BeidouLegacySubframe(201, 64, 3, 587082, (0x389038FE,), (0x39038F,))
    monkeypatch.setattr(cli, "extract_beidou_nav", lambda regions: (beidou,))

    assert cli.main() == 0
    output = capsys.readouterr().out
    report = json.loads(dest.read_text())
    if option == "--no-native-nav":
        assert "native_nav" not in report
        assert "GPS LNAV" not in output
        assert "GLONASS FDMA" not in output
        assert "BeiDou legacy" not in output
    else:
        assert "GPS LNAV (1 parity-checked subframes)" in output
        assert "GLONASS FDMA (1 Hamming-checked strings)" in output
        assert "BeiDou legacy (1 BCH-checked subframes)" in output
        assert "22c18d0d" in output and "0b7edaa35ffffdd9efd682" in output
        assert report["native_nav"] == [
            {
                "gps_lnav": [gps.manifest()],
                "glonass_fdma": [glonass.manifest()],
                "beidou_legacy": [beidou.manifest()],
                "galileo_fnav": [],
                "galileo_has": [],
            }
        ]


def test_report_details_carry_the_decoded_part_fields() -> None:
    report = _report(_snapshot())
    details = {detail["prn"]: detail for detail in report["details"]}
    assert details[7]["osnma"] == "440b8924a2"
    assert details[7]["sar"] == "954918"
    assert details[7]["sar_decoded"] == {
        "start": True,
        "long_rlm": False,
        "data_hex": "55246",
    }
    assert details[25]["word_type"] == 1
    assert details[7]["even"] is False
    assert details[25]["even"] is True


def test_extracted_snapshot_matches_direct_extraction() -> None:
    snapshot = _snapshot()
    regions = {
        "tracking": (TRACKING_BASE, snapshot.regions["tracking"]),
        "page_states": (PAGE_STATE_BASE, snapshot.regions["page_states"]),
    }
    assert snapshot.pages == extract_inav_pages(regions)


def _campaign() -> InavCampaign:
    return InavCampaign((_snapshot(),))


def test_render_page_row_shows_part_word_and_osnma() -> None:
    pages = {page.prn: page for page in _campaign().pages}
    row = render_page(pages[7])
    assert "  7  " in row
    assert "odd/nom" in row
    assert "96c71102e24928a55246905500c0ebed" in row
    assert "440b8924a2" in row
    assert row.endswith("954918")
    assert "yes" in row


def test_render_page_row_marks_alert_and_invalid() -> None:
    pages = {page.prn: page for page in _campaign().pages}
    assert "odd/alert" in render_page(pages[32])
    assert "  no " in render_page(pages[11])


def test_render_campaign_renders_all_sections() -> None:
    text = render_campaign(_campaign())
    assert "Galileo I/NAV page capture" in text
    assert "Snapshots:             1" in text
    assert "Pages:                 10 (10 unique)" in text
    assert "2, 3, 7, 8, 10, 11, 12, 16, 25, 32" in text
    assert "Application restored:  yes" in text
    assert "Captured page parts" in text
    assert "PRN    Ch  Part        Word  Valid" in text
    assert "OSNMA activity" in text
    assert "Checksum-verified words\n----------------------\n-" in text
    assert "Window decode audits" in text
    assert text.count("-") >= 2


def test_snapshot_activity_reports_presence_without_header_status() -> None:
    text = render_campaign(_campaign())
    assert "  7 " in text
    assert "test/0/end_of_chain" not in text
    assert "Observed" in text
    assert "yes" in text
    activity = _report(_campaign())["osnma_activity"]
    assert isinstance(activity, dict)
    assert activity["prns"][7]["observed_osnma"] is True
    assert activity["prns"][7]["headers"] == []


def test_campaign_report_lists_raw_sar_fields() -> None:
    fields = _report(_campaign())["sar_fields"]
    assert isinstance(fields, list)
    assert len(fields) == 3
    assert next(field for field in fields if field["prn"] == 7)["sar"] == "954918"


def test_campaign_report_keeps_raw_parts_and_audits_per_snapshot() -> None:
    first = _snapshot()
    regions = first.memory_windows
    base, page_states = regions["page_states"]
    regions["page_states"] = (base, bytes(len(page_states)))
    second = InavSnapshot.from_regions(regions, application_restored=True)

    report = _report(InavCampaign((first, second)))
    details = report["snapshot_details"]
    assert isinstance(details, list)
    assert details[0]["snapshot_index"] == 1 and len(details[0]["details"]) == 10
    assert details[1]["snapshot_index"] == 2 and details[1]["details"] == []
    audits = report["window_audits"]
    assert isinstance(audits, list)
    assert any(row["snapshot_index"] == 1 and row["decoded"] for row in audits)
    assert all(row["decoded"] is None for row in audits if row["snapshot_index"] == 2)


def test_archived_tracking_replays_raw_pages_and_utc_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _snapshot()
    tracking, states = first.regions["tracking"], first.regions["page_states"]
    window = tracking.ljust(PAGE_STATE_BASE - TRACKING_BASE, b"\0") + states
    started = datetime(2026, 11, 21, 17, tzinfo=UTC)
    finished = datetime(2026, 11, 21, 17, 0, 3, tzinfo=UTC)
    snapshot = InavSnapshot.from_regions(
        {"tracking": (TRACKING_BASE, window)},
        application_restored=True,
        capture_started_utc=started,
        capture_finished_utc=finished,
    )
    monkeypatch.setattr(cli, "capture_inav_campaign", _campaign_of(snapshot))
    archive, result = tmp_path / "ram", tmp_path / "nav.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture",
            "--save-tracking",
            str(archive),
            "--summary",
            "--json",
            str(result),
        ],
    )

    assert cli.main() == 0
    assert "Captured page parts" not in capsys.readouterr().out
    bin_path = archive / "tracking-0001.bin"
    assert bin_path.read_bytes() == window
    original = json.loads(result.read_text())
    assert original["tracking_archive"][0]["capture_started_utc"] == started.isoformat()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture",
            "--tracking-ram",
            str(bin_path),
            "--summary",
            "--json",
            str(result),
        ],
    )
    assert cli.main() == 0
    replayed = json.loads(result.read_text())
    assert replayed["snapshot_details"] == original["snapshot_details"]
    assert replayed["native_nav"] == original["native_nav"]
    assert replayed["window_audits"] == original["window_audits"]
    bin_path.write_bytes(window + b"\0")
    with pytest.raises(ValueError, match="checksum"):
        cli.main()


def test_render_word_row_shows_fields_and_timing() -> None:
    word = InavWord(
        word_type=4,
        content=bytes(16),
        iod_nav=58,
        svid=2,
        timing=None,
    )
    row = render_word(word)
    assert row == "   4      58     2       -  -"
    timed = InavWord(
        word_type=5,
        content=bytes(16),
        iod_nav=None,
        svid=None,
        timing=WordTiming(week_number=1248, time_of_week=345655),
    )
    assert render_word(timed) == "   5       -     -    1248  345655"


def test_render_audit_row_and_empty_section() -> None:
    audit = PageWindowAudit(
        prn=12,
        sync_offset=49,
        viterbi_errors=33,
        tail_valid=False,
        ssp=None,
        decoded=bytes.fromhex("130225b0d8d602c7b602e443db9340"),
    )
    row = render_audit(audit)
    assert row == (" 12    49      33  no        -  130225b0d8d602c7b602e443db9340")
    text = render_campaign(_campaign(), audits=[audit])
    assert "Window decode audits" in text
    assert row in text
    empty = render_campaign(_campaign(), audits=[])
    assert "Window decode audits" in empty
    assert "Decoded\n-" in empty
