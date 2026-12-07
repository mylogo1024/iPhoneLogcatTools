from __future__ import annotations

import unittest

from PySide6.QtCore import QCoreApplication

from app.core.log_entry import parse_ios_line, parse_logcat_line, short_timestamp
from app.core.log_model import COL_PROCESS, LogModel


class CoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def make_entry(self, seq: int, level: str = "I", message: str = "hello") -> object:
        return parse_logcat_line(
            f"11-27 12:00:00.{seq:03d}  100  101 {level} TestTag: {message}", seq
        )

    def test_parse_threadtime_line(self) -> None:
        entry = parse_logcat_line(
            "2026-11-27 14:32:10.123  1234  1256 I PackageManager: done", 7
        )
        self.assertEqual(entry.timestamp, "2026-11-27 14:32:10.123")
        self.assertEqual(entry.pid, 1234)
        self.assertEqual(entry.tid, 1256)
        self.assertEqual(entry.level, "I")
        self.assertEqual(entry.tag, "PackageManager")
        self.assertEqual(entry.message, "done")

    def test_parse_unknown_line(self) -> None:
        entry = parse_logcat_line("--------- beginning of main", 1)
        self.assertEqual(entry.level, "-")
        self.assertEqual(entry.message, "--------- beginning of main")

    def test_parse_ios_syslog_line(self) -> None:
        entry = parse_ios_line(
            "Nov 27 17:38:03.453733 kernel(Sandbox)[0] <Error>: Sandbox: deny(1) network", 3
        )
        self.assertEqual(entry.timestamp, "Nov 27 17:38:03.453733")
        self.assertEqual(entry.tag, "kernel(Sandbox)")
        self.assertEqual(entry.package, "kernel")
        self.assertEqual(entry.pid, 0)
        self.assertEqual(entry.level, "E")
        self.assertEqual(entry.message, "Sandbox: deny(1) network")

    def test_parse_ios_unified_line(self) -> None:
        entry = parse_ios_line(
            "2026-11-27 17:38:03.453733+0800 DemoApp[123:456] <Fault>: fatal crash", 4
        )
        self.assertEqual(entry.tag, "DemoApp")
        self.assertEqual(entry.pid, 123)
        self.assertEqual(entry.tid, 456)
        self.assertEqual(entry.level, "F")

    def test_parse_ios_levels(self) -> None:
        cases = {
            "Debug": "D",
            "Info": "I",
            "Notice": "I",
            "Warning": "W",
            "Error": "E",
            "Fault": "F",
        }
        for name, expected in cases.items():
            entry = parse_ios_line(f"Nov 27 17:38:03.453733 app[1] <{name}>: msg", 0)
            self.assertEqual(entry.level, expected)

    def test_ios_and_android_entries_share_columns(self) -> None:
        model = LogModel(capacity=10)
        model.append_entries(
            [
                parse_logcat_line("11-27 12:00:00.001  100  101 I Tag: android", 0),
                parse_ios_line("Nov 27 17:38:03.453733 app[1] <Error>: ios", 1),
            ]
        )
        self.assertEqual(model.visible_count(), 2)
        model.set_levels(["E"])
        self.assertEqual(model.visible_count(), 1)
        self.assertEqual(model.entry_at(0).message, "ios")

    def test_multiline_stack_is_merged(self) -> None:
        model = LogModel(capacity=100)
        raw = [
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: FATAL EXCEPTION: DataApi-B",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: Process: com.heytap.health, PID: 31724",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: com.heytap.base.KeystoreNotFound: key is null",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \tat a.b.C.d(SourceFile:118)",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \t... 12 more",
            "11-27 16:58:52.000 1234 1234 I Other: next",
        ]
        model.append_entries([parse_logcat_line(r, i) for i, r in enumerate(raw)])

        self.assertEqual(model.rowCount(), 2)
        first = model.entry_at(0)
        self.assertTrue(first.is_multiline)
        self.assertEqual(len(first.extra_lines), 4)
        self.assertIn("SourceFile:118", first.full_message())

    def test_multiline_can_be_reverted(self) -> None:
        model = LogModel(capacity=100)
        raw = [
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: FATAL EXCEPTION: X",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \tat a.b(F.java:1)",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \tat c.d(G.java:2)",
        ]
        model.append_entries([parse_logcat_line(r, i) for i, r in enumerate(raw)])
        self.assertEqual(model.rowCount(), 1)

        model.set_merge_multiline(False)
        self.assertEqual(model.rowCount(), 3)

        model.set_merge_multiline(True)
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(len(model.entry_at(0).extra_lines), 2)

    def test_continuation_requires_same_process_and_tag(self) -> None:
        model = LogModel(capacity=100)
        raw = [
            "11-27 16:58:51.485 100 100 E A: first",
            "11-27 16:58:51.485 200 200 E B: \tat x.y(SourceFile:1)",
        ]
        model.append_entries([parse_logcat_line(r, i) for i, r in enumerate(raw)])
        self.assertEqual(model.rowCount(), 2)

    def test_multiline_search_matches_continuation(self) -> None:
        model = LogModel(capacity=100)
        raw = [
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: FATAL EXCEPTION: X",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \tat com.secret.Hidden.run(S.java:9)",
        ]
        model.append_entries([parse_logcat_line(r, i) for i, r in enumerate(raw)])
        self.assertEqual(model.match_count("secret.Hidden"), 1)
        self.assertEqual(model.find("secret.Hidden"), 0)

    def test_package_filter_matches_keyword_in_merged_continuation(self) -> None:
        model = LogModel(capacity=100)
        raw = [
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: FATAL EXCEPTION: X",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \tat com.secret.Hidden.run(S.java:9)",
        ]
        model.append_entries([parse_logcat_line(r, i) for i, r in enumerate(raw)])

        model.set_packages(["secret.Hidden"])
        self.assertEqual(model.visible_count(), 1)
        self.assertIn("secret.Hidden", model.entry_at(0).full_message())

        model.set_packages([])
        self.assertEqual(model.visible_count(), 1)

    def test_package_filter_reveals_tail_when_later_continuation_matches(self) -> None:
        model = LogModel(capacity=100)
        model.set_packages(["late.keyword"])
        raw = [
            "11-27 16:58:51.485 100 100 E AndroidRuntime: FATAL EXCEPTION: X",
            "11-27 16:58:51.485 100 100 E AndroidRuntime: \tat a.b(C.java:1)",
            "11-27 16:58:51.485 100 100 E AndroidRuntime: \tat late.keyword.d(E.java:2)",
        ]
        model.append_entries([parse_logcat_line(r, i) for i, r in enumerate(raw)])

        self.assertEqual(model.total_count(), 3)
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(len(model.entry_at(0).extra_lines), 2)

    def test_parse_ps_variants(self) -> None:
        from app.core.adb import parse_ps_output

        pid_comm = parse_ps_output("PID COMM\n31724 com.heytap.health")
        self.assertEqual(pid_comm[31724], "com.heytap.health")

        full = parse_ps_output(
            "USER PID PPID VSZ RSS WCHAN ADDR S NAME\n"
            "u0_a135 7368 2217 9285444 181136 0 0 S com.heytap.colorfulengine"
        )
        self.assertEqual(full[7368], "com.heytap.colorfulengine")

    def test_capacity_trims_oldest(self) -> None:
        model = LogModel(capacity=3)
        model.append_entries([self.make_entry(i) for i in range(5)])
        self.assertEqual(model.total_count(), 3)
        self.assertEqual(model.visible_count(), 3)
        self.assertEqual(model.entry_at(0).seq, 2)
        self.assertEqual(model.entry_at(2).seq, 4)

    def test_level_filter(self) -> None:
        model = LogModel(capacity=10)
        model.append_entries(
            [self.make_entry(0, "I"), self.make_entry(1, "E"), self.make_entry(2, "W")]
        )
        model.set_levels(["E", "W"])
        self.assertEqual(model.visible_count(), 2)
        self.assertEqual(model.entry_at(0).level, "E")

    def test_package_filter(self) -> None:
        model = LogModel(capacity=10)
        entries = [
            self.make_entry(0, message="com.demo.app started"),
            self.make_entry(1, message="unrelated"),
        ]
        entries[0].package = "com.demo.app"
        model.append_entries(entries)
        model.set_packages(["com.demo"])
        self.assertEqual(model.visible_count(), 1)
        self.assertEqual(model.entry_at(0).seq, 0)

    def test_search_next_and_previous_wrap(self) -> None:
        model = LogModel(capacity=10)
        model.append_entries(
            [
                self.make_entry(0, message="alpha"),
                self.make_entry(1, message="beta"),
                self.make_entry(2, message="alpha again"),
            ]
        )
        self.assertEqual(model.find("alpha", 0, 1), 2)
        self.assertEqual(model.find("alpha", 2, 1), 0)
        self.assertEqual(model.find("alpha", 0, -1), 2)
        self.assertEqual(model.match_count("alpha"), 2)
        self.assertEqual(model.find("missing"), -1)

    def test_pid_map_refresh_keeps_scroll_without_filters(self) -> None:
        model = LogModel(capacity=10)
        model.append_entries([self.make_entry(0)])
        resets: list[int] = []
        model.modelAboutToBeReset.connect(lambda: resets.append(1))

        model.set_pid_map({100: "com.demo.app"})
        # 没开应用筛选/查询时，包名只影响进程列，不应整表 reset
        self.assertEqual(resets, [])
        self.assertEqual(
            model.data(model.index(0, COL_PROCESS)), "com.demo.app (100)"
        )

    def test_pid_map_refresh_resets_when_query_uses_package(self) -> None:
        model = LogModel(capacity=10)
        model.set_query("app:com.demo")
        model.append_entries([self.make_entry(0)])
        resets: list[int] = []
        model.modelAboutToBeReset.connect(lambda: resets.append(1))

        model.set_pid_map({100: "com.demo.app"})
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(resets, [1])

    def test_pid_map_refresh_skips_reset_for_text_only_query(self) -> None:
        model = LogModel(capacity=10)
        model.set_query("msg:hello")
        model.append_entries([self.make_entry(0)])
        resets: list[int] = []
        model.modelAboutToBeReset.connect(lambda: resets.append(1))

        model.set_pid_map({100: "com.demo.app"})
        # 查询不看包名，可见性不变，不需要整表 reset
        self.assertEqual(resets, [])
        self.assertEqual(model.rowCount(), 1)

    def test_app_filter_is_exact_and_keeps_subprocesses(self) -> None:
        model = LogModel(capacity=10)
        entries = [
            parse_logcat_line(f"11-27 12:00:00.{index:03d}  {pid}  1 I Tag: msg", index)
            for index, pid in enumerate([100, 101, 102, 103])
        ]
        model.set_pid_map(
            {
                100: "com.demo.app",
                101: "com.demo.app:push",
                102: "com.demo.other",
                103: "com.demo.app2",
            }
        )
        model.append_entries(entries)

        model.set_apps(["com.demo.app"])
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual({entry.pid for entry in model.visible_entries()}, {100, 101})
        # 选中应用后只保留该应用的日志，其他应用不再占用容量
        self.assertEqual(model.total_count(), 2)

        model.set_apps([])
        self.assertEqual(model.rowCount(), 2)

    def test_app_filter_capacity_counts_only_selected_app(self) -> None:
        model = LogModel(capacity=3)
        model.set_pid_map({100: "com.demo.app", 200: "com.demo.other"})
        model.set_apps(["com.demo.app"])
        model.append_entries(
            [
                parse_logcat_line(f"11-27 12:00:00.{index:03d}  200  1 I Tag: other{index}", index)
                for index in range(5)
            ]
        )
        model.append_entries(
            [
                parse_logcat_line(
                    f"11-27 12:00:00.{index + 10:03d}  100  1 I Tag: app{index}", index + 10
                )
                for index in range(5)
            ]
        )
        self.assertEqual(model.total_count(), 3)
        self.assertEqual(
            [entry.message for entry in model.visible_entries()],
            ["app2", "app3", "app4"],
        )

    def test_dead_pid_keeps_app_logs_after_resolve(self) -> None:
        model = LogModel(capacity=10)
        model.set_pid_map({100: "com.demo.app"})
        model.set_apps(["com.demo.app"])
        model.append_entries(
            [parse_logcat_line("11-27 12:00:00.001  100  1 I Tag: before crash", 0)]
        )
        self.assertEqual(model.rowCount(), 1)

        # 应用崩溃后 PID 从 ps 里消失，旧日志不应被筛掉
        model.set_pid_map({200: "com.demo.app"})
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model.entry_at(0).package, "com.demo.app")

    def test_crash_process_line_keeps_app_attribution(self) -> None:
        model = LogModel(capacity=10)
        model.set_pid_map({200: "com.demo.other"})
        model.set_apps(["com.demo.app"])
        raw = [
            "11-27 12:00:00.001 31724 31859 E AndroidRuntime: FATAL EXCEPTION: main",
            "11-27 12:00:00.001 31724 31859 E AndroidRuntime: Process: com.demo.app, PID: 31724",
            "11-27 12:00:00.001 31724 31859 E AndroidRuntime: \tat a.b(F.java:1)",
        ]
        model.append_entries([parse_logcat_line(line, index) for index, line in enumerate(raw)])

        self.assertEqual(model.rowCount(), 1)
        head = model.entry_at(0)
        self.assertEqual(head.package, "com.demo.app")
        self.assertIn("Process: com.demo.app", head.full_message())

    def test_new_pid_entries_appear_after_resolve(self) -> None:
        model = LogModel(capacity=10)
        model.set_apps(["com.demo.app"])
        model.append_entries(
            [parse_logcat_line("11-27 12:00:00.001  300  1 I Tag: restarted", 0)]
        )
        self.assertEqual(model.rowCount(), 0)

        model.set_pid_map({300: "com.demo.app"})
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model.entry_at(0).package, "com.demo.app")

    def test_keyword_filter_matches_tag_and_message(self) -> None:
        model = LogModel(capacity=10)
        model.append_entries(
            [
                self.make_entry(0, message="first"),
                parse_logcat_line("11-27 12:00:00.001  100  101 E SpecialTag: second", 1),
            ]
        )
        model.set_keywords(["specialtag"])
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model.entry_at(0).message, "second")

        model.set_keywords(["first"])
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model.entry_at(0).message, "first")

    def test_short_timestamp_normalizes_platforms(self) -> None:
        self.assertEqual(short_timestamp("11-27 16:58:51.485"), "11-27 16:58:51.4850")
        self.assertEqual(short_timestamp("Nov 27 17:38:03.453733"), "11-27 17:38:03.4537")
        self.assertEqual(short_timestamp("2026-11-30 17:38:03.453733"), "11-30 17:38:03.4537")
        self.assertEqual(short_timestamp("11-27 16:58:51.485", "HH:mm:ss"), "16:58:51")
        self.assertEqual(
            short_timestamp("2026-11-30 17:38:03.453733", "YYYY-MM-DD HH:mm:ss.SSSS"),
            "2026-11-30 17:38:03.4537",
        )
        self.assertEqual(short_timestamp(""), "")

    def test_parse_pm_packages(self) -> None:
        from app.core.adb import looks_like_process, parse_pm_packages

        output = (
            "package:com.demo.one\n"
            "package:com.demo.two\n"
            "package:com.demo.one\n"
            "WARNING: linker: unused\n"
        )
        self.assertEqual(parse_pm_packages(output), ["com.demo.one", "com.demo.two"])

        self.assertTrue(looks_like_process("com.demo.one"))
        self.assertTrue(looks_like_process("com.demo.one:push"))
        self.assertTrue(looks_like_process("system_server"))
        self.assertFalse(looks_like_process("[kworker/0:0H]"))
        self.assertFalse(looks_like_process(".dataservices"))
        self.assertFalse(looks_like_process(""))

    def test_data_roles(self) -> None:
        from PySide6.QtCore import Qt

        from app.core.log_model import COL_LEVEL, COL_MESSAGE, COL_PROCESS, COL_TAG, COL_TIME

        model = LogModel(capacity=10)
        entry = parse_logcat_line("11-27 16:58:51.485  100  101 W TestTag: hello", 0)
        entry.package = "com.demo.app"
        model.append_entries([entry])

        self.assertEqual(
            model.data(model.index(0, COL_TIME), Qt.DisplayRole), "11-27 16:58:51.4850"
        )
        self.assertEqual(model.data(model.index(0, COL_LEVEL), Qt.DisplayRole), "W")
        self.assertEqual(model.data(model.index(0, COL_PROCESS), Qt.DisplayRole), "com.demo.app (100)")
        self.assertEqual(model.data(model.index(0, COL_TAG), Qt.DisplayRole), "TestTag")
        self.assertEqual(model.data(model.index(0, COL_MESSAGE), Qt.DisplayRole), "hello")
        self.assertIsNotNone(model.data(model.index(0, COL_LEVEL), Qt.ForegroundRole))
        # 整行按级别着色：标签、内容与级别列同色，时间、进程保持灰阶
        level_color = model.data(model.index(0, COL_LEVEL), Qt.ForegroundRole)
        self.assertEqual(model.data(model.index(0, COL_TAG), Qt.ForegroundRole), level_color)
        self.assertEqual(model.data(model.index(0, COL_MESSAGE), Qt.ForegroundRole), level_color)
        self.assertNotEqual(model.data(model.index(0, COL_TIME), Qt.ForegroundRole), level_color)
        self.assertNotEqual(model.data(model.index(0, COL_PROCESS), Qt.ForegroundRole), level_color)
        self.assertIsNone(model.data(model.index(0, COL_LEVEL), Qt.FontRole))
        self.assertEqual(
            model.data(model.index(0, COL_TIME), Qt.TextAlignmentRole),
            int(Qt.AlignLeft | Qt.AlignVCenter),
        )
        self.assertIsNone(model.data(model.index(0, COL_TIME), Qt.DecorationRole))
        self.assertIsNone(model.data(model.index(99, COL_TIME), Qt.DisplayRole))

    def test_time_and_process_display_formats(self) -> None:
        from PySide6.QtCore import Qt

        from app.core.log_model import (
            COL_PROCESS,
            COL_TIME,
            PROCESS_FORMAT_PACKAGE,
            PROCESS_FORMAT_PACKAGE_PID,
        )

        model = LogModel(capacity=10)
        entry = parse_logcat_line("11-27 16:58:51.485  100  101 W TestTag: hello", 0)
        entry.package = "com.demo.app"
        model.append_entries([entry])

        model.set_time_format("HH:mm:ss.SSSS")
        self.assertEqual(model.data(model.index(0, COL_TIME), Qt.DisplayRole), "16:58:51.4850")
        model.set_time_format("MM-DD HH:mm:ss")
        self.assertEqual(model.data(model.index(0, COL_TIME), Qt.DisplayRole), "11-27 16:58:51")

        model.set_process_format(PROCESS_FORMAT_PACKAGE)
        self.assertEqual(model.data(model.index(0, COL_PROCESS), Qt.DisplayRole), "com.demo.app")
        model.set_process_format(PROCESS_FORMAT_PACKAGE_PID)
        self.assertEqual(
            model.data(model.index(0, COL_PROCESS), Qt.DisplayRole), "com.demo.app (100)"
        )

    def test_estimated_save_size_tracks_merges_and_clear(self) -> None:
        model = LogModel(capacity=10)
        self.assertEqual(model.estimated_bytes(), 0)

        head = "11-27 16:58:51.485  100  101 W TestTag: hello"
        cont = "11-27 16:58:51.485  100  101 W TestTag: \tat a.b(C.java:1)"
        model.append_entries([parse_logcat_line(head, 0)])
        head_size = len(model.all_entries()[0].format_line().encode("utf-8")) + 1
        self.assertEqual(model.estimated_bytes(), head_size)

        model.append_entries([parse_logcat_line(cont, 1)])
        cont_entry = parse_logcat_line(cont, 1)
        extra = len(cont_entry.message.encode("utf-8")) + 1
        cont_line = len(cont_entry.format_line().encode("utf-8")) + 1
        self.assertEqual(model.estimated_bytes(), head_size + extra + cont_line)
        exported = sum(len(e.format_line().encode("utf-8")) + 1 for e in model.all_entries())
        self.assertEqual(model.estimated_bytes(), exported)

        model.set_merge_multiline(False)
        exported = sum(len(e.format_line().encode("utf-8")) + 1 for e in model.all_entries())
        self.assertEqual(model.estimated_bytes(), exported)

        model.clear()
        self.assertEqual(model.estimated_bytes(), 0)

    def test_default_capacity_and_eviction_size(self) -> None:
        self.assertEqual(LogModel().capacity(), 200_000)

        model = LogModel(capacity=1)
        model.append_entries([parse_logcat_line("11-27 16:58:51.485 1 1 I A: first", 0)])
        model.append_entries([parse_logcat_line("11-27 16:58:51.485 1 1 I A: second", 1)])
        self.assertEqual(model.total_count(), 1)
        survivor = model.all_entries()[0]
        self.assertEqual(model.estimated_bytes(), len(survivor.format_line().encode("utf-8")) + 1)

    def test_filter_changes_keep_merged_lines(self) -> None:
        model = LogModel(capacity=10)
        raw = [
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: FATAL EXCEPTION: X",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \tat a.b(F.java:1)",
            "11-27 16:58:51.485 31724 31859 E AndroidRuntime: \tat c.d(G.java:2)",
        ]
        model.append_entries([parse_logcat_line(r, i) for i, r in enumerate(raw)])
        model.set_levels(["E"])
        model.set_keywords(["c.d"])
        model.set_keywords([])
        model.set_levels(list("VDIWEF-"))

        self.assertEqual(model.rowCount(), 1)
        head = model.entry_at(0)
        self.assertEqual(len(head.extra_lines), 2)
        self.assertIn("G.java:2", head.full_message())

    def test_capacity_trim_keeps_filter_consistent(self) -> None:
        model = LogModel(capacity=3)
        entries = [
            parse_logcat_line(f"11-27 16:58:5{i}.000  100  101 {level} T: m{i}", i)
            for i, level in enumerate(["E", "I", "E", "I", "E"])
        ]
        model.append_entries(entries)
        self.assertEqual(model.total_count(), 3)

        model.set_levels(["E"])
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual([model.entry_at(i).message for i in range(2)], ["m2", "m4"])

        model.set_levels(list("VDIWEF-"))
        self.assertEqual(model.rowCount(), 3)

    def test_append_entries_enforces_capacity_with_valid_rows(self) -> None:
        model = LogModel(capacity=2)
        bad: list[tuple[int, int]] = []
        model.rowsAboutToBeInserted.connect(
            lambda parent, first, last: bad.append((first, last)) if first < 0 else None
        )
        model.rowsAboutToBeRemoved.connect(
            lambda parent, first, last: bad.append((first, last)) if first < 0 else None
        )
        model.append_entries([self.make_entry(i, message=f"hello {i}") for i in range(5)])
        self.assertEqual(bad, [])
        self.assertEqual(model.total_count(), 2)
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(
            model.estimated_bytes(),
            sum(len(entry.format_line().encode("utf-8")) + 1 for entry in model.all_entries()),
        )

    def test_merged_continuations_count_toward_capacity(self) -> None:
        model = LogModel(capacity=2)
        model.append_entries([parse_logcat_line("11-27 16:58:51.485 100 100 I Tag: head", 0)])
        model.append_entries(
            [
                parse_logcat_line(
                    f"11-27 16:58:51.{i + 1:03d} 100 100 I Tag:   at a.b{i}(C.java:1)", i + 1
                )
                for i in range(10)
            ]
        )
        self.assertLessEqual(model.total_count(), 2)
        self.assertEqual(
            model.estimated_bytes(),
            sum(len(entry.format_line().encode("utf-8")) + 1 for entry in model.all_entries()),
        )

    def test_level_field_accepts_regex(self) -> None:
        model = LogModel(capacity=10)
        self.assertEqual(model.set_query("level:/E|F/"), "")
        model.append_entries([self.make_entry(0, "E"), self.make_entry(1, "I")])
        self.assertEqual(model.rowCount(), 1)

    def test_leading_or_is_an_operator(self) -> None:
        model = LogModel(capacity=10)
        self.assertEqual(model.set_query("| crash"), "")
        model.append_entries([self.make_entry(0, message="crash here")])
        self.assertEqual(model.rowCount(), 1)

    def test_time_query_follows_display_format(self) -> None:
        model = LogModel(capacity=10)
        model.set_query("time:12:00")
        model.append_entries([self.make_entry(0)])
        self.assertEqual(model.rowCount(), 1)
        model.set_time_format("YYYY-MM-DD")
        self.assertEqual(model.rowCount(), 0)

    def test_pid_map_refresh_updates_search_and_export(self) -> None:
        model = LogModel(capacity=10)
        model.append_entries([self.make_entry(0)])
        model.set_pid_map({100: "com.demo.app"})
        self.assertEqual(model.find("com.demo.app"), 0)
        self.assertIn("[com.demo.app]", model.entry_at(0).format_line())
        self.assertEqual(
            model.estimated_bytes(),
            sum(len(entry.format_line().encode("utf-8")) + 1 for entry in model.all_entries()),
        )

    def test_reset_pid_maps_clears_learned_package_only(self) -> None:
        model = LogModel(capacity=10)
        model.append_entries([self.make_entry(0)])
        model.set_pid_map({100: "com.demo.app"})
        model.append_entries(
            [parse_ios_line("Nov 27 17:38:03.453733 DemoApp[100] <Error>: ios", 1)]
        )
        model.reset_pid_maps()
        self.assertEqual(model.entry_at(0).package, "")
        self.assertEqual(model.entry_at(1).package, "DemoApp")

    def test_set_capacity_keeps_size_estimate(self) -> None:
        model = LogModel(capacity=5)
        model.append_entries([self.make_entry(i) for i in range(5)])
        model.set_capacity(2)
        self.assertEqual(model.total_count(), 2)
        self.assertEqual(
            model.estimated_bytes(),
            sum(len(entry.format_line().encode("utf-8")) + 1 for entry in model.all_entries()),
        )

    def test_worker_results_carry_generation_token(self) -> None:
        from app.core import tasks

        original = tasks.resolve_packages
        try:
            tasks.resolve_packages = lambda adb, serial, packages: {100: "com.demo.app"}
            signals = tasks.PackageSignals()
            seen: list[tuple[int, object]] = []
            signals.resolved.connect(lambda token, result: seen.append((token, result)))
            worker = tasks.PackageResolver("adb", "serial", ["all"], signals, token=7)
            worker.run()
            self.assertEqual(seen, [(7, {100: "com.demo.app"})])
        finally:
            tasks.resolve_packages = original


    def test_download_adb_extracts_and_verifies(self) -> None:
        import io
        import subprocess
        import sys
        import tempfile
        import zipfile
        from pathlib import Path

        from app.core import adb as adb_module

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr("platform-tools/adb", "fake-adb")
            bundle.writestr("platform-tools/AdbWinApi.dll", "dll")
            bundle.writestr("platform-tools/AdbWinUsbApi.dll", "dll")
        payload = buffer.getvalue()

        class FakeResponse:
            headers = {"Content-Length": str(len(payload))}

            def __init__(self) -> None:
                self._stream = io.BytesIO(payload)

            def read(self, size: int = -1) -> bytes:
                return self._stream.read(size)

            def __enter__(self) -> "FakeResponse":
                return self

            def __exit__(self, *args: object) -> None:
                return None

        original_dir = adb_module.managed_adb_dir
        original_open = adb_module.urllib.request.urlopen
        original_run = adb_module._run
        original_which = adb_module.shutil.which
        original_archive = adb_module._ADB_ARCHIVES.get(sys.platform)
        try:
            # 强制走 urllib 分支，避免测试依赖本机是否安装 curl
            adb_module.shutil.which = lambda name: None
            with tempfile.TemporaryDirectory() as tmp:
                adb_module.managed_adb_dir = lambda: Path(tmp) / "adb"
                adb_module._ADB_ARCHIVES[sys.platform] = "fake.zip"
                adb_module.urllib.request.urlopen = lambda url, timeout: FakeResponse()
                adb_module._run = lambda args, timeout: subprocess.CompletedProcess(
                    args, 0, "Android Debug Bridge version 1.0.41", ""
                )
                seen: list[tuple[int, int]] = []
                path = adb_module.download_adb(lambda done, total: seen.append((done, total)))
                self.assertEqual(Path(path).name, "adb.exe" if sys.platform == "win32" else "adb")
                self.assertEqual(Path(path).read_bytes(), b"fake-adb")
                self.assertEqual(seen[-1], (len(payload), len(payload)))
        finally:
            adb_module.managed_adb_dir = original_dir
            adb_module.urllib.request.urlopen = original_open
            adb_module._run = original_run
            adb_module.shutil.which = original_which
            if original_archive is None:
                adb_module._ADB_ARCHIVES.pop(sys.platform, None)
            else:
                adb_module._ADB_ARCHIVES[sys.platform] = original_archive


    def test_environment_manager_reports_missing_tools(self) -> None:
        from unittest.mock import patch

        from app.core import environment
        from app.core.ios import IOSTools

        with patch.object(environment, "find_adb", return_value=""):
            manager = environment.EnvironmentManager(environment.PLATFORM_ANDROID)
            self.assertEqual([status.name for status in manager.missing()], ["adb"])
            self.assertTrue(manager.missing()[0].downloadable)
        with patch.object(environment, "find_adb", return_value="/usr/bin/adb"):
            self.assertEqual(
                environment.EnvironmentManager(environment.PLATFORM_ANDROID).missing(), []
            )
        # 用户手动指定的路径必须被视为已满足，否则每次启动都误报缺失
        with patch.object(environment, "find_adb", return_value=""):
            manager = environment.EnvironmentManager(
                environment.PLATFORM_ANDROID, current_path="/custom/adb"
            )
            self.assertEqual(manager.missing(), [])

        tools = IOSTools("", "", "", "")
        with patch.object(environment, "find_ios_tools", return_value=tools):
            manager = environment.EnvironmentManager(environment.PLATFORM_IOS)
            self.assertEqual(
                [status.name for status in manager.missing()],
                ["idevicesyslog", "idevice_id", "ideviceinfo"],
            )
            self.assertFalse(any(status.downloadable for status in manager.missing()))

    def test_environment_manager_download_dispatch(self) -> None:
        from unittest.mock import patch

        from app.core import environment

        manager = environment.EnvironmentManager(environment.PLATFORM_ANDROID)
        with patch.object(environment, "download_adb", return_value="/tmp/adb") as download:
            self.assertEqual(manager.download("adb"), "/tmp/adb")
            download.assert_called_once()

        ios = environment.EnvironmentManager(environment.PLATFORM_IOS)
        with self.assertRaises(RuntimeError) as caught:
            ios.download("idevicesyslog")
        self.assertIn("暂不支持自动下载", str(caught.exception))

    def test_download_failure_leaves_no_managed_adb(self) -> None:
        import subprocess
        import tempfile
        from pathlib import Path

        from app.core import adb as adb_module

        original_dir = adb_module.managed_adb_dir
        original_which = adb_module.shutil.which
        original_run = adb_module.subprocess.run
        try:
            with tempfile.TemporaryDirectory() as tmp:
                adb_module.managed_adb_dir = lambda: Path(tmp) / "adb"
                adb_module.shutil.which = lambda name: "/usr/bin/curl"
                adb_module.subprocess.run = lambda *a, **kw: subprocess.CompletedProcess(
                    a[0], 22, "", "curl: (22) HTTP error"
                )
                with self.assertRaises(RuntimeError):
                    adb_module.download_adb()
                self.assertFalse((Path(tmp) / "adb" / "adb").exists())
                self.assertEqual(adb_module.managed_adb_path(), "")
        finally:
            adb_module.managed_adb_dir = original_dir
            adb_module.shutil.which = original_which
            adb_module.subprocess.run = original_run

    def test_invalid_managed_adb_is_ignored(self) -> None:
        import subprocess
        import tempfile
        from pathlib import Path

        from app.core import adb as adb_module

        original_dir = adb_module.managed_adb_dir
        original_run = adb_module._run
        try:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "adb"
                target.mkdir()
                (target / "adb").write_bytes(b"broken")
                adb_module.managed_adb_dir = lambda: target
                adb_module._run = lambda args, timeout: subprocess.CompletedProcess(
                    args, 1, "", "not an adb"
                )
                self.assertEqual(adb_module.managed_adb_path(), "")
        finally:
            adb_module.managed_adb_dir = original_dir
            adb_module._run = original_run

    def test_run_timeout_ignores_inherited_pipe_holder(self) -> None:
        """子进程的子孙进程占住输出句柄时，超时后必须立刻返回而不是永久阻塞。

        Windows 上第一次调用 adb 会拉起常驻的 adb server，它继承管道写端；
        之前用 subprocess.run(stdout=PIPE) 会在 kill() 后卡在 communicate()。
        """
        import subprocess
        import sys
        import time

        from app.core import adb as adb_module

        code = (
            "import subprocess, sys, time;"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(45)']);"
            "time.sleep(45)"
        )
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            adb_module._run([sys.executable, "-c", code], timeout=2)
        self.assertLess(time.monotonic() - started, 20)

    def test_build_executable_paths_for_single_file(self) -> None:
        import importlib.util
        from pathlib import Path
        from unittest.mock import patch

        root = Path(__file__).resolve().parents[1]
        module_spec = importlib.util.spec_from_file_location(
            "build_script", root / "scripts" / "build.py"
        )
        assert module_spec and module_spec.loader
        module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(module)

        dist = Path("/tmp/iphone-logcat-dist")
        with patch.object(module.sys, "platform", "darwin"):
            self.assertEqual(
                module.executable_path(dist, "iPhoneLogcatTools"),
                dist / "iPhoneLogcatTools.app/Contents/MacOS/iPhoneLogcatTools",
            )
        with patch.object(module.sys, "platform", "win32"):
            self.assertEqual(
                module.executable_path(dist, "iPhoneLogcatTools"),
                dist / "iPhoneLogcatTools.exe",
            )
        with patch.object(module.sys, "platform", "linux"):
            self.assertEqual(
                module.executable_path(dist, "iPhoneLogcatTools"),
                dist / "iPhoneLogcatTools",
            )


if __name__ == "__main__":
    unittest.main()
