# NexusPHP parser fixtures

These small synthetic pages were handwritten for mt-helper. They contain no real
tracker account, cookie, passkey, torrent or copied application implementation.

The parser's DOM conventions were checked against the official upstream project:

- Repository: https://github.com/xiaomlove/nexusphp
- Branch examined: `php8`
- Immutable reference: `4393aea9c039de17dc3900e03c2c4b1199470339`
- Upstream license: GNU GPL version 2 (`LICENSE` in that revision).
- `include/functions.php`: `table.torrents`, nested `table.torrentname`, header
  icons (`size`, `time`, `seeders`, `leechers`), `#info_block`, promotion classes
  (`free`, `twoupfree`, `halfdown`, `pro_free`, etc.), and the dated `title`
  attribute in the promotion's remaining-time span.
- `public/details.php`: `h1#top`, `download.php?id=…`, the labelled size value,
  and `#peercount`.
- `public/userdetails.php` and `lang/{chs,cht,en}`: current-user profile headings
  and uploaded/downloaded/bonus field labels.
- `nexus/Exam/Exam.php` and `include/functions.php`: the authenticated `.msg-alert`
  examination banner, title and date range, and each indicator's target, current
  value and explicit pass result. The KamePT adapter and tests independently parse
  these conventions; an absent banner never implies a passed examination.

Only interoperability facts (selectors, labels and meanings) were used. The
parser and test pages are independently written; no upstream PHP implementation
or full page template is bundled here.

Missing promotion markers remain unknown. A verified free badge with no explicit
deadline remains free with an unknown deadline. An omitted timestamp is never
interpreted as a permanent promotion. Detail descriptions and recommendations
are deliberately outside the promotion parser's scope.

The integration tests serve these files on loopback and run a real headless
Chromium, including JavaScript DOM updates, Cookie isolation, authenticated
torrent download, and cancellation. Install the pinned project dependencies and
run `python -m playwright install chromium` first. Set
`MT_HELPER_TEST_BROWSER=1` to include these tests in a test run.
