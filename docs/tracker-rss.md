# Daily RSS checks for game trackers

In **Settings → Version Tracking**, enter an **RSS URL** for a new or existing
formula site. Select **Test RSS Feed** before saving. Enter the site's base URL
as well to see which links VaultPlay can use to add new trackers.

The preview shows the game names, versions, builds and dates that the tracker
recognizes. Type part of a game name to filter the list. A dash means that
value wasn't detected. An unmatched link is outside the configured site or
appears to point to another sequel.

**Live feed** means VaultPlay just downloaded the listings. **Cached feed**
means it reused a recent result. A preview leaves settings, tracker history
and gap detection unchanged. In local mode a successful preview stays in
memory for up to 24 hours. In shared mode testing a URL uses the same
daily reservation and shared results as a scheduled check, even before
you save the site.

Choose **Add Formula Site** for a new site or **Save Site** for an existing one.
Enable **Auto-check for Updates** for scheduled checks.
Use **Backfill Library** to search for existing games the site has never
checked. Clear the URL to resume ordinary page checks for that site.

## Search and update behavior

VaultPlay checks the daily RSS feed first for new library games, backfills and
wishlist items. A match with a usable link saves the tracker directly, even
when the version is unknown. Only new titles without a usable match need a
site search. If the feed is unavailable, new games still get that first site
search. A failed feed never triggers a library-wide recheck.

After that first search, the feed covers both found and missing games.
If a previously missed game's name changes, VaultPlay tries the corrected
name against the cached feed before repeating the site search.
VaultPlay indexes each feed once for the library and wishlist, even if several
platforms share the URL. It reads versions from the item title or the beginning
of the description. It keeps the saved link and version when an item disappears
or provides no new version. A new listing without a readable version can be
saved with an unknown version.

Use an RSS feed with game names in item titles and links under the tracker's
base URL. For example, **Hades II – v1.2** can match **Hades 2** without
matching **Hades**. Saved links keep their exact paths. Shared listings keep numeric post identifiers
in query parameters named `p`, `page_id` or `id`. Other query parameters and
credentials are omitted from the shared listing links.

## Schedule and missed updates

Under each saved RSS URL, **RSS last checked** shows the latest feed request
in local time. **Listings last updated** shows when VaultPlay first saw the
current set of parsed listings. It changes when listings change, including a
version edit to an existing entry. Reading the cache leaves both times alone.
After a failed request, the row also shows the last successful check, if any.
The preview shows when its live or cached data was fetched.

Scheduled checks and **Check All Now** use one request per URL every 24
hours, including failed attempts. In **Fully local** mode each PC checks
independently. In **Shared on network** mode all PCs using the same mounted
catalog and exact RSS URL share that daily request. The first PC reserves
the poll before contacting the site. Other PCs read the parsed results.
A missing mount pauses shared checks. The daily results survive restarts.
If VaultPlay is closed when a check comes due, the next
launch picks it up. The regular check interval still controls other sites
and SteamDB patch feeds. Connected PCs reuse matching ordinary tracker page
results for the configured interval up to 24 hours. SteamDB patch feeds are
also shared by App ID, including rate-limit cooldowns.

VaultPlay remembers item IDs from each successful check, using GUIDs first
and falling back to links or titles. The library and wishlist use the same
download and keep separate histories so one can catch up later.

| Previous IDs | Current IDs | Action |
| --- | --- | --- |
| None | 1–10 | Save the first list and use its matches. |
| 1–10 | 10–19 | One ID overlaps. Read updates from RSS only. |
| 10–19 | 20–29 | No overlap. Check only older games absent from the new feed. |
| 20–29 | Empty or unreadable | Keep the last good list and try the feed again the next day. |

Gap recovery skips games checked in the last 24 hours and every game
matched in the current feed, even when the version is unchanged or missing.
For the rest, VaultPlay visits saved links and runs the site search for games
that have no saved link. A failed page lookup
does not trigger another site-wide search the following day if the feeds
overlap. Changing the feed URL
starts a new history. Sites with no feed continue using their existing rules.


## Review or dismiss a result

The game page shows which tracker matched, the feed title, the match reason,
the version when available and the original feed check time in UTC.
**Cached** means the listing came from a saved snapshot. Reusing it preserves
that timestamp. A different version from a page check hides the earlier RSS explanation. **Dismiss this version** hides
the current update for that game and tracker. **Restore update** brings it
back. A new release can appear even when the tracker reuses the same URL.
These actions use the stored feed result and do not trigger another request.
