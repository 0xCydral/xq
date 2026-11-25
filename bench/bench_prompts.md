# Shared task text (identical in both arms)

B1: Read the X post https://x.com/theo/status/2107615261893464226 and report: the author's handle, the post's full text, the quoted post's author handle and text, and whether the post has a video and its length in seconds.

B2: Give the full text of X post 2103101321209597981 (it is longer than 280 characters), and the title and approximate word count of the X Article attached to post 2101982527871131955.

B3: Unroll the X thread that https://x.com/trq212/status/2105734199286345742 belongs to. List every post of the thread in order: its id and its first 8 words.

B4: List the 5 most-liked replies to https://x.com/ClaudeDevs/status/2105721434807083061 written by accounts other than @ClaudeDevs: handle, reply id and like count.

B5: List every post by @ClaudeDevs published since 2026-10-01 that has at least 1,000 likes: id, date and like count.

B6: How many followers does @theo have on X, and what are his 3 most recent original posts (not reposts, not replies)? Give ids and the first 8 words of each.

B7: What are people on X saying about Claude Code "mods" in the last week? Give 3 representative posts (author, link, one-line gist) and summarize the main reactions in 3 bullets, citing the posts or replies each bullet rests on.

# Arm A preamble (baseline tools)

Answer the question using the X-reading tools available in your environment, except `xq` and direct FxTwitter v2 API calls. Stop after about 25 tool calls. Report what you found and what failed. Do not modify project files.

# Arm B preamble (xq)

Answer the question with the installed `xq` command. Start with `xq --help` to find the relevant verb. Do not fetch X directly or modify project files.

# Shared answer format

Answer the task, then end with exactly these two lines:
CALLS: <number of tool calls you made>
FAILED: <what failed, or none>
