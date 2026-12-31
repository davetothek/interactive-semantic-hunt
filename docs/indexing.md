# Index

The index persists in SQLite under `$XDG_DATA_HOME/ish/`, one file per scanned
tree. A refresh parses only the changed files and embeds only new text. A renamed
file embeds nothing again.

**A search only reads.** It answers at once from what is stored, writes nothing to
the index, and looks for no changed file. Then the [ish daemon](#keep-the-index-current) refreshes
each index that the search read, also when the search names a folder of the tree or
a parent of several trees. So the next search finds your last edit. When the index
is old, the search [says so](#how-old-an-index-is). To find an edit in this search,
put `--refresh` before the query:

```sh
ish --refresh "parse the config file" project/docs
```

Beside each index file, a `-matrix-v2` file holds the vectors of the model in
use. A search maps that file into memory instead of reading every vector out
of SQLite, which takes longer for each new process. A search reads past a file
older than the index, so you can delete it at any time. A refresh that changes the
index writes the file again, and no search does. Until then, each new process that
searches the index reads the vectors out of SQLite.

A search builds no index. `ish index` builds it, or brings it up to date, and says
how many chunks it holds:

```sh
ish index project/docs
```

The [ish daemon](#keep-the-index-current) does the work, and `ish index` shows its
progress. It [starts a daemon](#when-ish-starts-the-daemon) when none runs.

In a folder of a tree that has an index, `ish index` brings the index of that
tree up to date. The folder gets no index of its own. When that index holds
nothing of the folder, `ish index` says so. A folder with no index and with
indexes below it gets none either. `ish index` there refreshes the indexes below.
With `--no-federate`, a search reads no index below its path, so `ish index` then
also builds the index of the folder.

`ish index` refreshes each index at or below the path, and each place and tree of
`sources`. It warns of each one that stays as it is. The exit code is 1 when the
index of the path stays as it is, or when no index got a refresh.

Each index records the tree it was built from, so searching a directory also
searches every index below it. Index the parts of a large project separately and
search the whole from its root:

```sh
ish index project/docs         # index one part
ish index project/firmware     # and another
ish "how is exposure set" project    # searches both
```

When a release changes how files divide into chunks, the next refresh
reads every file again under the new division and embeds only text it has
never seen. Until then a search finds the old chunks. Parsing a
10,000-file tree costs seconds. Embedding it costs hours, and a vector is
keyed by its text, so none of that is paid twice.

Pass `--no-federate` to use only the index of the exact path.

A search needs no right to write the directory of the index. When SQLite cannot open
the file there, because a program that stopped left a `-wal` file beside it, the
search names the file. `ish index` stops with an error when it may not write.

### Who does the work

| Command | Where the refresh runs |
|---|---|
| a search, a question, a listing, the picker, a chat, the window, `Ish.refresh()` | in the ish daemon, after the first answer |
| `ish index PATH`, `ish --refresh`, Refresh and Build in the window, `Ish.index()` | in the ish daemon |
| `ish index --here PATH`, `Ish.index(here=True)` | in the process of the command |
| each command with `--no-cache` | in the process of the command, and the index stays in memory |

Ctrl+c ends `ish index`, and not the refresh in the daemon. The command says so and
exits with 130. The next `ish index` of the tree shows the rest of the work. To
stop the refresh too, run `ish daemon stop`. Each file that it wrote stays.

When the daemon dies during the work, ish starts another one and asks again, once.
After a second time it ends with an error that names the log of the daemon.

When no daemon can start, such as with `daemon = "never"`, `ish index` ends with
exit 1 and names `ish index --here`. ish refuses `--here` while a daemon answers
that writes the same index directory.

The daemon reads the config files alone. ish names each option of the line or of the
environment that does not reach it, such as `--ollama-host`. The daemon keeps the
[environment that it started with](#when-ish-starts-the-daemon), such as
`OLLAMA_HOST`. After you correct such a variable, run `ish daemon restart`. With the
service, set `ollama_host` in your config file.

The daemon writes the warnings of a run about files, such as one that it cannot
parse, to its log, which `ish daemon status` names. To see them on the terminal, run
`ish index --here`.

## How old an index is

Beside each index file, a `.checked` file holds the time when the last complete
check of the tree ended, and nothing about the tree. A check that finds no
change records its time too, and writes nothing to the index. `index_status` of
`ish mcp` has the line `checked  : 3 h ago`.

A search, a question, and a listing write what is not current on stderr, after the
results. The exit code stays. The picker, the chats, and the window show the same
texts once the refresh ends, and the step of the refresh until then. `ish mcp`
gives them in the `note` of a reply. Over HTTP, a client gets the age alone:

| Text | When |
|---|---|
| none | the last check is less than 2 minutes old, or less than `refresh_seconds` |
| `The index of TREE was checked 3 h ago. The ish daemon checks it now.` | the index is older |
| `The ish daemon refreshes the index of TREE: reading 120 of 800 files. ...` | a refresh runs |
| `The index of TREE was checked 3 h ago. The ish daemon refreshes A, B first.` | other trees come first |
| `The index of TREE was checked 3 h ago. No ish daemon ...` | no daemon can refresh it. The text gives the reason and the command to use |
| `The last refresh of TREE failed: ...` | the daemon could not refresh it. The text gives the reason |
| `The index of TREE can be incomplete. ...` | no complete check is on record |

What the daemon does stays in the text for 2 minutes. After that, a program that
heard nothing new gives the age alone. The same holds for a daemon that gave no
answer, because it can answer again. A reason that a person has to change, such as
`daemon = "never"`, stays in the text, and so does a failed refresh until a check
ends.

The picker, a chat, and the window ask the daemon for a refresh as they open, and so
does `Ish.refresh()`. When no daemon does that refresh, the text says so, however new
the last check is.

A command waits for the daemon after the results, a little more than 2 seconds at
most. In that time it finds out that a daemon hangs, and names it. When a daemon
needs longer to start, the text gives the age alone. A search of a tree with no index
asks a daemon that runs whether it builds that index now. When this daemon does not
answer, the search waits for a few seconds, and then says only that there is no index.

For several indexes, ish names the one in the worst state, and of these the one
checked longest ago. The indexes of the tree come first. When each of them is
current, or the tree has none, ish names a source beside the tree that is not. From
Python, `Ish.reach()` gives the text, and `Ish.checks()` the time of each index of
the tree.

A check counts only when it reaches its end and covers the whole tree of the
index. A run that somebody stops records no time. Two more runs record none:

- A run that cannot list the top folder of the tree.
- A run in which a server does not give a changed file that it listed. While
  the server does not give that file, the index keeps its older time.

A file or a folder on the disk, inside the tree, that ish cannot read does not
stop the time. ish keeps the chunks that it has of that file or folder.

When there is no time, `index_status` says `not on record`. That is so for an index that
only a release up to 0.29.0 refreshed, until the next complete check. Such a
release records no time, so after it refreshes an index, ish gives the older
time. `ish --forget` removes the file with the index.

## One program writes an index at a time

Several programs can read one index at one time, also while another program
writes it. Only one program writes it. The others do one of these:

| Program | While another program writes the index |
|---|---|
| A search, a question | It does not wait. It reads what is stored. When the daemon has to wait for the other program, the search says so. |
| The picker, a chat, the window | It reads what is stored at once. Behind that, it asks the daemon again each second, until the other program ends. The status line says that it waits. |
| The daemon | It leaves the index out of that round and refreshes the others. It looks again after 1 s, then after 2 s, 4 s, and so on, up to `refresh_seconds`, or 30 s when that is 0. |
| `ish mcp` | It reads what is stored at once. `index_status` says that the refresh waits for another program. |
| Refresh in the window | It waits behind the window and says so, and then refreshes the index. The window stays in use. To open another tree ends the wait of the open tree. To open, remove, or delete a tree of the list ends the wait of that tree. |
| `ish index`, `ish --refresh` | It asks the daemon, which refreshes an index once for all who ask. When a program beside the daemon writes the index, it waits, says so, and asks again. When a `--forget` came first, it builds the index again. |
| `ish --forget`, `ish --sweep` | It waits, says so, and then does its work. `--sweep` waits for each index of the repository. The first refresh of a new index of the repository waits for a sweep. |
| Delete the index in the window | It deletes nothing and says who writes the index. |

Ctrl+c ends a wait. A wait can be long, because a first index of a large tree
takes hours.

The lock is a file beside the index, with `.lock` after the name of the index
file. The vectors that the indexes of a repository share have such a file too.
An index outside a repository keeps its own vectors, so its one lock is enough.
The system frees the lock when a program ends or dies, so the file alone
says nothing. ish never deletes the file, and `ish --forget` leaves it. Do not
delete it while a program uses the index, because a second program can then
write beside the first. An ish release with no such lock ignores it, so start
each `ish daemon` and `ish mcp` that runs again after an update.

Where the file system has no locks, ish warns once and goes on without one.
When the lock file does not open, nobody can tell whether another program
writes the index. `ish index`, `--refresh`, `--forget`, and `--sweep` then stop
with an error that names the file. The daemon refreshes nothing then, and a search
says so and reads what is stored.
The usual cause is a file that root or another user owns. Give it to your user
with `chown`. The daemon warns once, tries again after 30 s and then less often,
and records no finished check for that round. `ish doctor` shows the time of the last
complete one, and says why the last refresh failed. The log of the daemon names the
index too.

## Two releases of ish and one index

Two releases of ish can run at once, such as a new `ish` beside an old
`ish-mcp` that nobody started again. The newer release wins, and an older one
takes no index back:

| The index | What an older ish does |
|---|---|
| A newer ish divided its files in another way | It leaves the index as it is and warns once in a process. It adds, updates, and removes no file. A search still answers from the index. |
| It holds the files of a package of `extensions` that this ish does not have | The same. |
| A newer ish wrote its tables or its vectors in a new form | It cannot read the index. It changes nothing, and says so. The other indexes of the search still answer. |

`ish index` ends with an error and exit 1 for such an index. The picker, a chat,
and the window say why it stays as it is, and show its results when they can read
it. `ish daemon` and `ish mcp` go on with their other trees. Update the older ish
to end each case, or install the package that is not there. `ish --version` gives
the release.

After an update, an index can have the tables of an older ish. A search changes
nothing, so it cannot read such an index. It says so and asks the daemon to convert
it. Search again a moment later. When another index answers, such as that of a source
or of a tree beside it, the search leaves such an index out and names it. The daemon
converts it then too.

A daemon that leaves an index gives the reason to each program that asks, such as
`ish daemon status`. Each client reads what is stored and says why the daemon leaves
the index. `ish doctor` names the index and the reason. Update the ish of that daemon,
and start it again.

To give the files of an index to the older ish all the same, run
`ish index --reindex PATH` with it. The newer ish then divides them again on its
next refresh. While a daemon of the newer ish runs, it does the work, and divides
the files as the newer ish does. So stop it first. `--reindex` does not take an index that
needs a package, and cannot take one whose tables are too new. To use the older
ish there, delete the index with `ish --forget PATH`, and build it again with
`ish index PATH`.

A release up to 0.29.0 does not know this rule. It takes the index of a newer ish
and builds it again. So start each `ish daemon` and `ish mcp` again after an
update. Two installs of one release with other options in their config files, or
with other versions of a package, still take one index from each other in turn.

When a file of the index is damaged, ish cannot change the tables for a new
release. It changes nothing, and each command of the tree names the file. A search
of a folder above it warns once and answers from the other indexes. `ish daemon`
goes on with its other trees. For a damaged index, run the command that ish gives,
`ish --forget PATH`, and build the index again. That command also deletes each
index of a folder below `PATH`. For a damaged store of vectors, delete the file
that ish names. Each index that has no copy of its vectors then embeds them again
on its next refresh.

## Keep the index current

`ish daemon` keeps the indexes of your trees current, for every client that
reads them. It keeps the folders that `watch_trees` names, and each other index for
10 minutes after its last use. It refreshes a watched folder as soon as it starts,
then every `refresh_seconds`, 30 by default, or when a client asks. It answers no
query. Add the folders once with `ish watch`, then start it:

```sh
ish watch ~/src/firmware ~/src/specs
ish daemon
```

It runs in the terminal until ctrl+c or `SIGTERM`. To start it at login in
place of that, [run it as a service](#run-it-as-a-service).

| Command | What it does |
|---|---|
| `ish watch PATH...` | adds folders to the list. It refuses a path that is no folder |
| `ish unwatch PATH...` | removes paths from the list, also when the folder is gone. Each index stays |
| `ish watch` | shows each path of the list, and what the daemon does with it. It leaves out the state of another checkout of the repository |
| `ish daemon status` | shows the version, the process, the age, and the index directory of the daemon that runs, and the state of each index that it knows. The exit code is 1 when no daemon answers |
| `ish daemon stop` | ends the daemon that runs, whoever started it |
| `ish daemon restart` | ends the daemon when one runs, and [starts one in the background](#when-ish-starts-the-daemon). The exit code is 1 when none can start |

`ish daemon stop` asks the daemon first, and waits until it is gone. When the
daemon does not answer, or stays, ish sends `SIGTERM` to its process, and
`SIGKILL` 7 seconds later. ish signals a process only when it is an `ish daemon`
of yours. Otherwise the command says so, with exit code 1. On Windows ish sends no
signal, because it cannot tell there which program a process runs. When the daemon
does not end, the command says how you can find its process in the Task Manager.

A stop is no switch for a service: the service starts a new daemon at the next
login, and soon after a `SIGKILL`. To remove the service, run `ish uninstall service`.

A daemon that runs reads the list again every 30 seconds, so a change needs no
restart. The daemon refreshes a new path as soon as a child is free, and keeps the
others as they are. It stops a refresh that only a removed path needs. With an empty list it says how to add a path, waits for one, and
[ends after an hour with no use](#when-the-daemon-ends-by-itself).

To delete an index too, run `ish --forget PATH` after `ish unwatch PATH`.
`--forget` refuses the index of a path in the list, because the daemon builds it
again. It tells a daemon that runs to stop its use of the index, and then deletes it.

The list is `watch_trees` in the config file of the user. You can write it there
yourself, and `ish watch` keeps your comments. The exception is a comment line
after a last path with no comma. A new path then removes the comments inside the
list. So write a comma after the last path too:

```toml
watch_trees = [
  "~/src/firmware",
  "~/src/specs",  # the standards
]
```

When the daemon cannot read that file, such as in the middle of an edit, it warns
once and keeps the last list. A config file in a tree cannot set `watch_trees`.

A container or a script can name the folders in a variable, separated by commas:

```sh
ISH_WATCH_TREES=/srv/docs ish daemon
```

The variable wins over the file. While your shell has it, `ish watch` shows its
paths, and `ish watch PATH` and `ish unwatch PATH` change nothing and say so. A
daemon with the variable keeps those paths until it stops.

To refresh a tree once, such as in a cron job or a hook, run `ish index PATH`.
It returns after the refresh, also when the daemon keeps the tree.

One daemon keeps all trees, with
[at most two refreshes at a time](#long-refreshes-and-files-that-stop-one). A second `ish daemon` of
the same user says so and exits. So a shell hook may start one without checking
first. A lock file in the data directory of the user decides which one stays.
Where the disk has no file locks, the daemon warns, and a second one stays too.

Each tree reads its own config. The config files alone decide
[what its index holds](configuration.md#options-that-decide-what-an-index-holds),
never a variable of the shell that started the daemon. When ish cannot read
the config file of a tree, the daemon warns, leaves that tree as it is, and keeps
the others current. After a failed refresh it tries again after 30 seconds, then
after 1, 5, and 30 minutes. A client that asks for a refresh ends the wait.

A path can hold several indexes, and one above it can hold its files. The daemon
keeps each of them. It keeps no other checkout of the repository: a worktree gets a
refresh while a program uses it, or when you watch it too. For a path inside another
path of the list, the daemon builds no index of its own, unless it is another
checkout of the same repository or a link that leads out of that path. The index of
the outer path holds the folder, unless git or an option leaves it out. When a path
is gone, the daemon warns, and leaves its index as it is. The path stays in the
list, and the other paths go on. The daemon looks again after the same waits, so a disk that comes back is
kept again.

Each index is refreshed on the `refresh_seconds` of its own tree. With 0, it is
refreshed as the daemon starts and when a client asks: the picker, a chat, the
window, `ish index`, or `--refresh`. A search and a listing ask for no refresh then,
so they can miss your last edits.

The daemon builds no new index below a path by itself, and none for a new worktree.
To add one, run `ish index` there. The daemon builds it, and keeps it with the others:

```sh
ish index ~/src/specs/new
```

The daemon refreshes each index in a child process. The child leaves after a
refresh that changed an index, and gives its memory back. The daemon itself keeps
about 32 MB, and asks the disk nothing about a tree. The list of processes shows
each child as `python -P -m ish.interfaces.indexer`.

A stop ends the refresh, and each file that the refresh wrote stays in the
index. The next refresh goes on from there:

| System | What a stop does |
|---|---|
| Linux, macOS | ctrl+c or `SIGTERM` ends the child and then the daemon, also in the middle of a refresh. The daemon kills a child that does not end in 6 seconds, and stops within 7 seconds, also with two children. After a second ctrl+c, it kills each child that does not end in 2 seconds. A child whose daemon was killed ends by itself. A parser that lets no other code of the child run delays that until its file ends. |
| Windows | ctrl+c ends the daemon within about a second, and the child ends with it. When docling reads a PDF at that time, that reader goes on to the end of the PDF. |

### Long refreshes and files that stop one

A first index can take hours, and a network disk can stop to answer. The daemon
goes on with the other trees meanwhile:

- A second child starts when the first one works for 10 seconds and other work
  waits. There is never a third, and never two for one index. The two share the
  embedding backend, so each is slower while both embed.
- When both work and more work waits, the newer refresh stops after a minute, at
  its next step. After two more minutes with no step, it stops in the middle of
  one. It keeps the vectors that it wrote, and goes on later. It then runs to its
  end, and one such refresh runs at a time.
- Two checkouts of one repository refresh in turn, because they share their
  vectors. A refresh of one that takes over a minute stops once for the other. It
  then runs to its end, and the other checkout waits for that. So a worktree can
  wait for hours while the main checkout gets its first index.
- The daemon ends a child that gives no sign for too long: 45 minutes while it
  looks for files, and 90 minutes while it reads or embeds them. That index rests
  for 6 hours, or until a client asks for a refresh.
- Before a refresh, a child finds out which indexes a path has. After 5 minutes
  with no answer, or after 3 when other work waits, the daemon ends it. A path that
  had an answer before rests for 6 hours, or until a client asks for a refresh. For any other path, the daemon
  tries again after 30 seconds, and waits longer after each failure in a row, up to
  30 minutes.

A parser can end its whole process, for example on a damaged file. When this
happens two times in a row to one index, the daemon names the file of the second
time in its log and leaves that file. The file keeps its old chunks, and the
other files of the tree get theirs. The daemon reads it again when the file
changes, when the parsers change, or after the daemon starts again. With several
such files, the daemon finds one in each try, 30 seconds apart. The tries come
less often when the system kills the process, as it does when memory is short, or
when each new version of one file ends the parser.

### When ish starts the daemon

Each program that reads or refreshes a stored index starts the daemon in the
background when none runs: a search, a question, a listing, the picker, a chat, the
window, `ish index`, and a call of `ish mcp` that searches, answers, or refreshes. So does `ish daemon restart`. A search starts it after its
results. A search of a tree with no index and a program with `--no-cache` start none.
Neither does a poll of `index_status`. When the [service](#run-it-as-a-service) is
installed, ish asks the system to start it. Without a service, or when the system
does not start it, ish starts the daemon as a process of its own. That daemon
outlives the terminal and the program that started it. On Windows a program can put
all that it starts in a group that ends with it. ish leaves such a group when the
group allows it. Otherwise that daemon ends with the group.

To let ish start none, set this in the config file of the user:

```toml
daemon = "never"
```

ish still uses a daemon that you or the service started. `ish daemon restart` still
starts an installed service, also one that is stopped. With no service, it ends the
daemon and says why it starts none. The other value is `"auto"`. With any other text, such
as `false`, the command ends no daemon and starts none, and names the two values.

A daemon that ish starts as a process gets few variables of your shell, such as
`PATH`, the directories of your files, your locale, your SSH agent, the proxies,
and `OLLAMA_HOST`. It gets no `ISH_*` variable, no key, no token, and no address that
holds a user or a password. So write an option for it, such as `watch_trees` or
`ollama_host`, in the config file.

ish looks for the new daemon for at most 5 seconds. When none answers, such
as after a mistake in the config file, run `ish daemon` in a terminal to see why.
A system that starts services slowly can also need more time than that.

### Two versions of ish

A machine can hold two installs of ish, or a window that runs since before an
update. All of them use the one daemon:

| The daemon that runs | What a program does that may start a daemon |
|---|---|
| has the same version, or a newer one | uses it |
| is older | ends it, and starts its own |
| is older, and the service started it | uses it. `ish daemon status` says how to let the service start the newer ish |
| has other messages than the program knows | uses no daemon, and says why. It still replaces an older one that no service started |
| writes another index directory | uses no daemon, and names both directories |

Only a newer ish replaces a daemon, and an older one then uses the new daemon. So
two installs do not replace each other in turn. A daemon that does not end within 10
seconds stays, and the program names its process. With `daemon = "never"`, ish
replaces none. `ish daemon status` and `ish daemon stop` replace none either, and
`stop` ends a daemon of each version.

A checkout of the source counts as the version that its last install wrote. Two
checkouts with one version use the daemon that runs, whichever started it. To run
the code of one of them, run `ish daemon restart` there.

### When the daemon ends by itself

The daemon writes one line that says why it ends. A service that systemd or
launchd runs starts again after each exit code but 0.

| When | Exit code | The service |
|---|---|---|
| the list is empty, and no program used the daemon for an hour | 0 | stays stopped until the next login, or until [a program starts it](#when-ish-starts-the-daemon) |
| the disk holds another version of ish, after an update | 75 | starts again with the new version, about 10 seconds later |
| the config names another `cache_dir` | 75 | starts again with the new directory, about 10 seconds later |

The daemon looks for the last two before each refresh, and every 30 seconds. A
refresh that runs then stops, and its next one starts where it left off. In a
terminal, and as a task on Windows, nothing starts the daemon again at once. The
next program that needs it does, and so does `ish daemon restart`.

A use is a call of a program that names a tree. A connection that is open, or a
question for the status, is no use. A daemon that runs from a checkout of the
source or an editable install does not end after a change of the version. While
a config file has a mistake, a daemon that runs goes on with what it read before.

`ish daemon --detached` is for a program that starts the daemon and leaves. It
writes the log to `daemon.log` in
[the state directory](configuration.md#where-ish-keeps-its-files), which only you
can read, and keeps one old file of at most 1 MB. For an error that ish did not
raise, the file gives the type, the place, and the reason of the system, such as
`Permission denied`, and no other text. The text of an error of ish can quote the
system, a server, or a value of your config. ish takes the user part and the query
out of each URL in it. Such a daemon also ends with the exit code 1 when a refresh
failed and none succeeded in the next 10 minutes. When the log cannot open, the
daemon runs with no log.

### Run it as a service

`ish install service` makes `ish daemon` a service of the user. It starts now, and at
each login, and keeps the folders of `watch_trees` current:

```sh
ish watch ~/src/firmware ~/src/specs
ish install service
ish watch
```

```text
/home/me/src/firmware  up to date, last check 40 s ago
/home/me/src/specs  waiting, last check 3 min ago
```

`ish install` says whether the service is installed and runs. `ish daemon stop` and
`ish daemon restart` end and start the daemon of the service too.
`ish uninstall service` stops the service and removes it. No step needs the rights of
an administrator:

| System | The service is |
|---|---|
| Linux | a unit of the systemd user manager, `~/.config/systemd/user/ish-daemon.service` |
| macOS | a LaunchAgent, `~/Library/LaunchAgents/io.github.davetothek.ish.daemon.plist` |
| Windows | a task of the Task Scheduler, `ish-daemon`, at logon |

The service runs the daemon with the Python that ish runs on, so it
needs no `ish` on the `PATH`. On Linux and macOS it keeps the `PATH` of
the shell that installed it. Each tree that a service keeps waits for
the embedding backend in turn, so a few large trees keep it busy.

A release up to 0.29.0 installed a service with another name. Its command line
names an option that is gone, so it ends with an error after the update. Run
`ish install service` once. It removes that service and installs this one, and
`ish uninstall service` removes both.

The switch Start at login on the Daemon card of `ish gui` installs and removes
the service, and the switch Watch of each tree adds it to `watch_trees`. `ish doctor` says
whether the service runs.

### What a search costs beside the daemon

A search walks no tree and embeds no file before it answers. Measured on a firmware
tree of 6,266 chunks, a cold query took 691 ms with a walk of the tree on its way, and
274 ms with no walk. While the daemon is in the middle of a refresh, the command says
so on stderr with the step, because the answer may not hold the latest edit yet.

A search goes first. Ollama serves one embedding request at a time, so a
query that arrives while the daemon of ish embeds waits for the text in flight, and
for nothing else: the daemon sends one text a request, the query leaves a
marker under the runtime directory, and the daemon holds its next request
back for 2 seconds after the last query. Measured beside a daemon embedding
chunks of about 250 tokens while a picker types 0.3 s apart, the first
keystroke costs 115 ms and every keystroke after it 23 ms, which is what a
query costs beside an idle Ollama. Beside chunks of about 1000 tokens the
first keystroke costs 45 ms, since Ollama reads a long text in pieces
and the query slips in between them. One text a request costs the daemon about
a fifth of its throughput on small chunks and nothing on large ones, and
changes no vector.

A program calls the daemon over a socket on Linux and macOS, and over a named pipe
on Windows. While the daemon runs, `daemon.json` in the
[data directory](configuration.md#where-ish-keeps-its-files) of ish names it.
`ish daemon status`, `stop`, and `restart` use it. When it does not open, such as
for a socket in a directory that others can enter, the log says so once, and
`ish daemon status` says why. The daemon keeps your trees all the same, and tries
again every 30 seconds.

- The socket is in the directory for run-time files, which only you can use.
- The pipe takes a program that proves a key. The daemon makes a new key at each
  start, and writes it to `daemon.json` alone. The rights of the data directory
  protect that file. In your profile, only you, the system, and the administrators
  can read it. When you set `XDG_DATA_HOME` to another place, make sure that no
  other user can read that place.

When no daemon can run, each program still answers from the stored index, and
says how old it is. `ish index --here` then refreshes an index in its own process.

## Worktrees and other checkouts

The vectors of a repository live in one shared store beside the indexes,
named after the repository the way git names it, so every checkout of the
repository reaches the same file. A vector is keyed by the text it stands
for, so a second checkout, such as a git worktree, finds the vectors of the
first and embeds only what differs. Measured on a firmware tree of 6260
chunks, a worktree shared 100 % of its chunk hashes with the main checkout
and embedded nothing. Parsing it took 0.9 s. Chunk rows and file stamps stay
in the index of each tree, because a result names a file to open.

A search reads only the indexes of the checkout it starts in, so a worktree
kept under `.claude/worktrees/` does not join a search of the main tree, and
a search from a directory above several checkouts shows each chunk once. An
index whose tree is gone is left out of every search and said so once.
`ish --forget PATH` removes it, and the index of every tree under `PATH`
too, so the path of a removed worktree reaches the subtrees it indexed. The
vectors stay in the shared store, because a checkout at an older commit still
needs the vectors of text the main checkout has since changed: on one firmware
tree, sweeping the vectors no index referenced took a worktree from 100 %
reuse to 87 %. Sweep them only on purpose, with `ish --sweep PATH`, which
deletes the vectors no index of the repository references.

A git submodule, or another repository that you cloned inside the tree, is not a
checkout of the same repository. The options of the tree decide whether it is a part
of the tree. If it is, then a search, a refresh, and `ish index` inside it use the
index of the tree, as they do in each other folder. git lists no file of a submodule,
so by default it is a tree of its own, and `ish index` there makes its index. To keep
one index, name the submodule in `unignore` of the tree, or set `git = false` there.
[Configure](configuration.md#options-that-decide-what-an-index-holds) says what makes
a submodule a part of the tree. An index that the submodule has already stays in use
until `ish --forget PATH` deletes it. A submodule that `sources` names also gets an
index of its own, because a search of another tree reads that index.

A Markdown or AsciiDoc file with no heading is one chunk, named after the
file, when it holds a line of prose. A file of attribute definitions,
includes, and table rows holds nothing a query asks for and stays out.
`index_status` and `Ish.status()` count the files that were read and
yielded nothing, so a tree of such files is not mistaken for an index.

The index records where each chunk is — its path, line range, kind, and name —
together with the embedding vector. It does not store the source, so it is not a
second readable copy of your code. Previews are read from the file, which also
means they always show the current content. A chunk of an Office file also
records its place: a section, a slide, or a range of cells. Its preview parses
the file again.
