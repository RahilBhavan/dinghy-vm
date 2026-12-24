"""Dinghy puts an idle virtual machine to sleep and wakes it when a request arrives.

  vm.py          one VM: start it, talk to it, save it, load it, remove it
  controller.py  when to sleep, and what to do with a request that arrives while the VM is asleep
  server.py      the Unix socket that requests arrive on
  report.py      measures how much memory sleeping gives back and what the next request pays
"""
