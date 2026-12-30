"""Limit what ish reads from a wiki.

The server decides how long an answer is and how many pages a tree has.
Each limit bounds the memory and the time that it can take. A listing past
a limit fails, and no limit shortens one, because the index drops a page
that a listing leaves out. ``_storage.py`` holds the limits of one page.
"""

# The most bytes of one answer. The text of a page has at most
# ``_storage.MAX_CHARS`` characters, and one takes at most 4 bytes.
ANSWER_BYTES = 64 * 1024 * 1024
# How long one step of a request may take, such as the start of its answer.
STEP_SECONDS = 60.0
# How long the body of one answer may take.
BODY_SECONDS = 120.0

# How many pages one request of a listing asks for. A server can send fewer.
PART = 200
# How many pages one question about changes asks for.
NEWEST = 25
# How many of the pages that a new list lacks ish asks for, one by one. A page
# that the last list lacked too comes on top of these.
LOST = 20
# How many pages of one list can be at a place that is not in the tree.
OUTSIDE = 20
# How far the count of a list can be from its pages with no warning. A wiki
# can count a page that it shows to nobody.
HIDDEN = 5
# How many pages one request reads. 25 pages with their texts take a server
# about as long as one part of a listing.
BATCH = 25
# How many pages with no text make ish look whether the wiki still gives one.
BAD = 10
# How many answers of one run can come too late. Each one holds the run for up
# to three minutes.
LATE = 3
# How many pages of one tree can have a note in the place of their text, because
# the wiki lists them and gives no text.
FAILED = 100
# How long one listing may take, with the second try. At 200 pages in 4 s, it
# ends at about 360,000 pages.
LISTING_SECONDS = 2 * 60 * 60.0
# The most pages of one listing.
PAGES = 2_000_000
# The most bytes that the paths of one listing take in memory. A deep tree
# repeats the titles of its parents in each path below them.
PATH_BYTES = 256 * 1024 * 1024
# The most pages above one page.
DEPTH = 100
# The most characters of a title in a path. The first line of the text of a
# page holds the whole title.
NAME_CHARS = 150

# The most bytes of the texts that a source keeps.
KEPT_BYTES = 64 * 1024 * 1024
