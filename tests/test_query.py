from __future__ import annotations

import unittest

from PySide6.QtCore import QCoreApplication

from app.core.log_entry import LogEntry
from app.core.log_model import LogModel
from app.core.query import LogQuery


def entry(
    message: str,
    tag: str = "App",
    level: str = "I",
    pid: int = 100,
    app: str = "com.demo",
    timestamp: str = "11-30 10:00:00.123",
) -> LogEntry:
    return LogEntry(
        seq=1,
        timestamp=timestamp,
        pid=pid,
        tid=1,
        level=level,
        tag=tag,
        message=message,
        package=app,
    )


def match(text: str, item: LogEntry) -> bool:
    return LogQuery(text).match(item, item.package)


class QuerySyntaxTest(unittest.TestCase):
    def test_uses_package_detection(self) -> None:
        # 裸条件会匹配包名，app: 字段直接看包名
        self.assertTrue(LogQuery("crash").uses_package)
        self.assertTrue(LogQuery("app:com.demo").uses_package)
        self.assertTrue(LogQuery("pkg:com.demo | tag:X").uses_package)
        # 只看标签、内容、级别、PID、时间时不依赖包名
        self.assertFalse(LogQuery("msg:crash").uses_package)
        self.assertFalse(LogQuery("tag:Net level:E pid:100 time:12:00").uses_package)

    def test_empty_matches_all(self) -> None:
        query = LogQuery("   ")
        self.assertTrue(query.is_empty)
        self.assertTrue(query.match(entry("anything"), "com.demo"))

    def test_single_term_ignores_case(self) -> None:
        self.assertTrue(match("CRASH", entry("app crash here")))
        self.assertFalse(match("crash", entry("app boom here")))

    def test_space_is_and(self) -> None:
        self.assertTrue(match("crash nexus", entry("Nexus crash")))
        self.assertFalse(match("crash nexus", entry("Nexus boom")))

    def test_pipe_and_or_keyword(self) -> None:
        self.assertTrue(match("crash | ANR", entry("ANR happened")))
        self.assertTrue(match("crash OR ANR", entry("crash happened")))
        self.assertFalse(match("crash OR ANR", entry("fine here")))
        # 单独的 or 是正文，不是运算符
        self.assertTrue(match("or", entry("either or")))

    def test_quoted_phrase(self) -> None:
        self.assertTrue(match('"connection refused"', entry("got connection refused")))
        self.assertFalse(match('"connection refused"', entry("connection reset refused")))

    def test_negation(self) -> None:
        self.assertTrue(match("-tag:Test", entry("hi", tag="App")))
        self.assertFalse(match("-tag:Test", entry("hi", tag="Test")))
        self.assertFalse(match("-pid:100", entry("hi", pid=100)))
        self.assertTrue(match("-pid:100", entry("hi", pid=101)))

    def test_regex_literal_and_prefix(self) -> None:
        self.assertTrue(match(r"/timeout \d+ms/", entry("timeout 250ms")))
        self.assertFalse(match(r"/timeout \d+ms/", entry("timeout xms")))
        self.assertTrue(match("re:err.*fail", entry("ERROR: operation fail")))
        self.assertTrue(match(r"-/crash/", entry("all good")))

    def test_regular_url_and_apostrophe_are_literal(self) -> None:
        self.assertTrue(match("http://example.com/a", entry("see http://example.com/a")))
        self.assertFalse(match("http://example.com/a", entry("see example.com/a")))
        self.assertTrue(match("don't", entry("don't panic")))

    def test_field_terms(self) -> None:
        self.assertTrue(match("tag:Foo", entry("x", tag="Foobar")))
        self.assertFalse(match("tag:Foo", entry("x", tag="Bar")))
        self.assertTrue(match("msg:crash app:com.demo", entry("crash")))
        self.assertFalse(match("msg:crash app:com.demo", entry("crash", app="com.other")))
        self.assertTrue(match("time:10:00", entry("x")))

    def test_level_filter(self) -> None:
        self.assertTrue(match("level:E,F", entry("x", level="F")))
        self.assertFalse(match("level:E,F", entry("x", level="W")))
        self.assertTrue(match("level:>=W", entry("x", level="E")))
        self.assertFalse(match("level:>=W", entry("x", level="I")))
        self.assertTrue(match("level:<W", entry("x", level="D")))

    def test_pid_filter(self) -> None:
        self.assertTrue(match("pid:100,200", entry("x", pid=200)))
        self.assertFalse(match("pid:100,200", entry("x", pid=300)))
        self.assertTrue(match("pid:>=150", entry("x", pid=300)))

    def test_invalid_regex_reports_error_and_matches_all(self) -> None:
        query = LogQuery("/[/")
        self.assertTrue(query.error)
        self.assertTrue(query.is_empty)
        self.assertTrue(query.match(entry("anything"), "com.demo"))

    def test_invalid_level_and_pid_report_error(self) -> None:
        self.assertIn("级别", LogQuery("level:X").error)
        self.assertIn("进程号", LogQuery("pid:abc").error)


class QueryModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self) -> None:
        self.model = LogModel()
        self.model.append_entries(
            [
                entry("Nexus crash boom", tag="App", level="E", pid=100),
                entry("timeout 250ms", tag="Net", level="I", pid=101),
                entry("slow frame", tag="Camera", level="W", pid=102),
                entry("crash in test", tag="Test", level="E", pid=103),
            ]
        )

    def test_set_query_filters_and_reports_error(self) -> None:
        self.assertEqual(self.model.set_query("crash"), "")
        self.assertEqual(self.model.rowCount(), 2)
        self.assertEqual(self.model.set_query("crash nexus"), "")
        self.assertEqual(self.model.rowCount(), 1)
        self.assertTrue(self.model.set_query("/[/"))
        self.assertEqual(self.model.rowCount(), 4)

    def test_query_combines_with_level_and_app(self) -> None:
        self.model.set_query("-tag:Test crash")
        self.assertEqual(self.model.rowCount(), 1)
        self.model.set_levels(["E"])
        self.assertEqual(self.model.rowCount(), 1)
        self.model.set_apps(["com.demo"])
        self.assertEqual(self.model.rowCount(), 1)
        # 换到别的应用后，旧应用的日志不再保留
        self.model.set_apps(["com.other"])
        self.assertEqual(self.model.rowCount(), 0)

    def test_keywords_api_is_or(self) -> None:
        self.model.set_keywords(["nexus", "slow"])
        self.assertEqual(self.model.rowCount(), 2)

    def test_new_entries_respect_query(self) -> None:
        self.model.set_query("level:E")
        self.model.append_entries([entry("later crash", level="E", pid=200)])
        self.assertEqual(self.model.rowCount(), 3)


if __name__ == "__main__":
    unittest.main()
