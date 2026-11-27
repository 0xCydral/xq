# A live recording of the real tool. Run from the repo root:  vhs docs/demo.tape
# It makes docs/assets/demo.gif and docs/assets/demo-poster.png from live reads of public posts.
Output docs/assets/demo.gif

Set Shell "bash"
Set Theme "Catppuccin Mocha"
Set FontSize 16
Set Width 1100
Set Height 700
Set Padding 24
Set TypingSpeed 45ms
Set Framerate 20
Set LoopOffset 0

# `xq` resolves to the source-tree entry point; the viewer never sees this block.
Hide
Type "export PS1='\[\e[2m\]~/xq\[\e[0m\] \[\e[32m\]❯\[\e[0m\] '" Enter
Type "alias xq='python3 ./xq.py'" Enter
Type "clear" Enter
Show

# 1. One post with media, in the human view.
Sleep 700ms
Type "xq get 2105721434807083061"
Sleep 400ms
Enter
Sleep 5s

# 2. A short thread as one connected column.
Ctrl+L
Sleep 300ms
Type "xq thread 2124959436640858475"
Sleep 400ms
Enter
Sleep 2500ms
Screenshot docs/assets/demo-poster.png
Sleep 3s

# 3. The same post the way an agent reads it: one line plus the status footer.
Ctrl+L
Sleep 300ms
Type "xq get 2105721434807083061 | cat"
Sleep 400ms
Enter
Sleep 5s
