# Why sleep and wake works

Six lessons. This page is the short version. The full version is the [textbook](textbook/dinghy-textbook.html), also split into [lessons](lessons/), and each one works through the example named here. Each lab is a small program you write.

**The whole idea in one paragraph.** A running computer is state: the contents of its memory, its CPU registers and its devices. Save that state, stop the machine, load the state later, and it continues from the next instruction. Waking is fast because Linux can connect the saved memory to the new machine without reading it all first. It fetches each piece when the machine touches it.

Unless a lesson says otherwise, numbers marked *measured* come from `demos/pages.py` on one laptop, called box (Ryzen 9 8940HX, Linux 7.2, Btrfs), run three times on December 23, 2026 with other work running.

## 1. Memory is a promise until you touch it

A program never sees physical memory. It uses **virtual addresses**, and the CPU translates each one to a physical location using a **page table** that the kernel fills in. Translation works in fixed blocks called **pages**, 4 KiB each here.

When a program asks for 1 GiB, Linux only writes down that this range of addresses is allowed. There is no physical memory behind it yet. On the first write to a page, the CPU finds no entry in the page table and stops the program with a **page fault**. The kernel finds a free physical page, fills it with zeros, adds the entry and lets the program retry the same instruction. The program never knows.

**Measured** (`touch`): asking for 1 GiB took about 5 µs and added 0.0 MiB of real memory. Touching 100 MiB of it then added 100.1 MiB, with 25,602 page faults. 100 MiB is 25,600 pages, so that is about one fault per page.

**Why it matters here:** a VM given 8 GB costs the host only the pages it has touched. A page fault is also a hook, a moment when the kernel can decide where a page's contents come from. Lesson 2 uses that hook.

**Lab 1:** ask for 1 GiB, touch every tenth page, and predict the memory use before you print it.

**Example to work through:** the program reads a page it has never written. What does it see, and why must the kernel guarantee that?

## 2. A file can stand in for memory

`mmap` connects a range of addresses to a file. As before, nothing is read at first. When the program touches a page, the fault handler fetches that part of the file.

Linux keeps file data it has read in spare memory, called the **page cache**. So a fault has two possible costs:

- **Minor fault:** the data is already in memory. The kernel only adds the page table entry.
- **Major fault:** the data must come from disk first.

**Measured** (`restore`, 1 GiB file, 2,000 pages touched):

| | File not in cache | File in cache |
|---|---|---|
| Read the whole file | 1,051 to 1,315 ms | 557 to 614 ms |
| Map the file | about 0.06 ms | about 0.06 ms |
| Then touch 2,000 pages | 162 to 371 ms | 6 to 7 ms |

Reading the file includes the time to set up a 1 GiB buffer. The demo turns off Linux's read-ahead, so every touch in the uncached column is its own trip to disk.

**Why it matters here:** the snapshot is a file. Map it and the VM can start at once, then pay for each page when it needs it. The cost hasn't vanished. It moved to after the start, and only pages that get used are paid for. If the VM soon touches most of its memory, one fault at a time can be slower than reading everything up front.

**Lab 2:** time both ways while touching 1%, 10% and 100% of the pages. Predict where they cross.

**Example to work through:** a wake looks instant, but the first command takes 300 ms. The second takes 5 ms. What happened?

## 3. Share until someone writes

Suppose ten VMs start from one snapshot file. They can all point at the same physical pages as long as they only read. With a **private** mapping, the kernel marks those pages read-only. The first write causes a fault, the kernel copies that one page for the writer, and the write goes to the copy. This is **copy-on-write**.

**Measured** (`cow`): two private maps of one 256 MiB file. Writing 1,000 pages (3.9 MiB) through one map used 3.9 MiB of new private memory. The other map and the file did not change.

**Why it matters here:** the snapshot stays intact, so it can be used again. Extra VMs cost only what they change. It also sets the limit: over time each VM writes to more pages, and the sharing wears away. The disk uses the same idea. A Btrfs **reflink** copies a disk image by sharing its blocks, then splits them on write.

**Lab 3:** map one file in two processes, write from one, and show from the other that nothing changed.

**Example to work through:** ten VMs share a 2 GB snapshot and each writes to 100 MB of it. Roughly how much memory do they need, and what assumption are you making?

## 4. A VM is an ordinary process

Modern CPUs have a special mode for running a guest operating system directly at near full speed. **KVM** is the part of Linux that controls that mode. **Firecracker** is a normal program that uses KVM.

- **Guest memory** is a range of Firecracker's own virtual memory. Lessons 1 to 3 therefore apply to a whole VM.
- **Each virtual CPU** is a thread in Firecracker. It asks KVM to run the guest until something needs attention.
- **A VM exit** is that moment: the guest touched a virtual device, or a page with nothing behind it. Control returns to the host, which deals with it and continues.

There are two translations now. The guest's page tables turn guest-virtual addresses into guest-physical ones. A second set, controlled by the host, turns those into real memory. The guest thinks it owns its physical memory, but it is still a promise by the host.

A container is different. Its programs use the host's kernel directly, so saving one means collecting state from all over that kernel. A VM keeps its whole kernel inside its own memory, which makes it a cleaner thing to save.

**Lab 4:** boot the tiny VM, find its process from the host, and explain its memory use. Then have the guest touch 50 MB and predict the change.

**Example to work through:** the guest frees 1 GB of memory. Does the host get it back? Why?

## 5. What a snapshot holds, and what it can't

Firecracker's snapshot has three parts ([Firecracker docs](https://github.com/firecracker-microvm/firecracker/blob/main/docs/snapshotting/snapshot-support.md), read December 23, 2026):

1. **The memory file:** all guest memory, which includes the guest kernel and every program in it.
2. **The state file:** virtual CPU registers and virtual device state.
3. **The disk files:** not part of what Firecracker saves. You must keep them, and they must match the moment of the snapshot.

The steps are pause, save, stop the process, then later start a new process, load and resume. On load, Firecracker maps the memory file privately. That is lessons 2 and 3, applied to a whole computer. The memory file has to stay in place while the woken VM runs.

Saving is the slow direction. A full snapshot writes out all guest memory, touched or not.

What breaks, because the world went on without the VM:

| Problem | Why |
|---|---|
| Open connections | The other side may have given up. Firecracker closes open host-to-guest (vsock) connections, and network connections aren't guaranteed to survive. |
| The clock | The guest slept through real time. Certificates, timers and logs can be wrong until it is corrected. |
| Randomness | Two VMs woken from one snapshot hold the same random state. They could create the same "secret" key. |
| Disk mismatch | Old memory with a newer disk can corrupt files. The guest's kernel believes things about the disk that are no longer true. |

One VM that sleeps and wakes, using each snapshot once, avoids the randomness problem. Clones don't.

**Lab 5:** snapshot a VM running a counter, kill it, restore it, and show the count continues. Then read `sleep` and `wake` in `dinghy/vm.py` and explain each step.

**Example to work through:** you wake a VM, let it run and write to its disk, then wake the *same snapshot* again with that disk. What can go wrong?

## 6. When to sleep, and how to prove it helped

Sleep too soon and you keep paying for saves and wakes. Sleep too late and memory sits idle. "Idle" is also hard to see. An agent waiting for a model reply uses no CPU but has an open connection that sleep would break. A build can be quiet for seconds while it waits for a disk.

Useful signals are recent requests, CPU use, running commands and open connections. No single one is enough.

Sleep pays off when the idle time is long compared with the cost of saving and waking. Three measurements test it:

- **Memory freed** on the host, counting the VM's process and not only what the guest reports
- **Time from request to first output**, not only until the VM says it resumed
- **Correctness**: the same programs are running with the same data

Report the slow cases as well as the middle one. If the middle wake takes 20 ms and one in a hundred takes 2 seconds, people will remember the 2 seconds. Say whether the snapshot was in the page cache too, because lesson 2 shows how much that changes.

**Lab 6:** sleep and wake one VM many times. Plot every wake time, cached and uncached, and explain the slowest one.

**Example to work through:** a VM gets a request every 30 seconds. Saving takes 2 seconds and waking takes 50 ms. Should it sleep between requests? What else do you need to know?

## Go deeper

