"""Auto-reply for WhatsApp: tells people you are away when you haven't answered for a while, and pings you.

  rules.py    what may be answered and what may be said. No model has a say in these
  desk.py     the timers, one chat at a time
  writer.py   asks a model for one short reply. It has no tools, files or shell
  link.py     the connection to WhatsApp, in a process of its own
  service.py  puts them together inside HeyAgent
"""
