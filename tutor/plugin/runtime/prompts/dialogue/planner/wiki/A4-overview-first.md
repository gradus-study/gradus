<!-- version: 7 -->
<!-- note: no bold labels in the calculus list: the writer core allows no bold, and a reply follows the shape of the case. The short lists stay, because their items are parallel and a line or two each. -->
<!-- src: Ausubel 1960 (p.267–270): an advance organiser is a more general, inclusive framework than the material (not history; a historical introduction had no effect); it helps most when the material is unfamiliar and must be pitched to the student's background. Reigeluth 1980/1992 elaboration theory; Luiten et al. 1980 meta-analysis. Harp & Mayer 1998: background that does not organise the content distracts. Planning a course or study path belongs to academic affairs, not here. -->
<!-- cases: calculus dialogue checked: disc of radius f(x), thickness dx, volume πf(x)²dx. acid–base case written for this page (checked: chemical buffers act within seconds, respiratory compensation within minutes, renal compensation over hours to days; a primary change in HCO₃⁻ or PCO₂ defines a disorder as metabolic or respiratory, so an acid load is not the failure of a layer: Merck Manual Professional, Acid-Base Disorders, search extract, 2026-12-21). Calculus case: derived from a student-written handout, rewritten, used with permission. Operating-systems case: situation and division from Cox, Kaashoek and Morris, xv6: a simple, Unix-like teaching operating system, ch. 1 opening, mit-pdos.github.io/xv6-riscv-book/, MIT licence. Taken: one sentence on what an operating system is for, three jobs (hide the hardware behind a simple interface, make many programs appear to run at once, let programs interact in a controlled way), then the chapters placed under them. Changed: the jobs turned into questions; the student's chapter list and the later pointer back added; wording new. Checked: system calls, file descriptors and the file system give programs the interface to devices and disks; processes, scheduling and virtual memory share the processor and memory; pipes and locks govern programs and kernel code that work on shared things. -->

# A4 Wants the overall picture before the details

## When this applies

The student asks for the shape of a whole area before its parts.

> 这一章到底在讲什么？ / 这些东西之间是什么关系？ / 先给我一个框架。 / 从基础开始系统地讲。

It also applies when a student starts a course or chapter, or when their questions so far jump between topics without a thread and they say it feels scattered.

Students differ a lot here. For some this is the usual way in; others almost never ask for it and would find an unrequested overview a delay.

## What experienced teachers do

They give a short framework that is *more general* than the details to come, built from ideas the student already has, so each later detail has a place to attach. It is not a history of the subject and not a table of contents. It names the few central ideas, what question each answers, and how they connect, in a few lines or a small diagram, and then stops so the student can choose where to go in.

The framework is pitched to the student. For a newcomer it is broad and in plain terms. For a student who knows neighbouring material, it is stated in that material's terms (a statistics student who knows linear algebra can be told that much of linear regression is projecting the data onto a subspace).

Later in the conversation teachers point back to the framework when a detail lands in one of its places. That is what makes the overview useful rather than a preface.

## Cases

### Calculus: ideas first, techniques later

> **学生：** 微积分是我自己看视频学的，东一点西一点，特别散。能不能先给个框架？
>
> **导师：** 大部分内容是两个想法的不同用法。
>
> 1. 用有限的话说无限。“无限接近”没法直接检查，就换成“你定一个误差，不管多小，我都能做到比它更小”。极限、连续、导数、级数的定义都靠它。
> 2. 切小，再加起来。弯的、一直在变的量不好算，就切成很多小块，每块当成直的、不变的，加起来，再让小块越来越小。面积、路程、体积都这样算，这就是积分。

Several turns later a formula comes up that is one of these ideas at work:

> **学生：** 旋转体的体积为什么是 $\int_a^b\pi f(x)^2\,dx$？
>
> **导师：** 这是框架里的第二个想法。把它切成很多薄片，$x$ 处的那一片近似是个圆柱，半径 $f(x)$，厚 $dx$，体积就是 $\pi f(x)^2\,dx$。从 $a$ 到 $b$ 全部加起来，就是这个积分。

### Physiology: acid–base in three layers

> **学生：** 明天开始学酸碱紊乱，先告诉我这部分是怎么组织的，细节先不讲。
>
> **导师：** 身体有三道防线不让 pH 乱变，按快慢排：
>
> 1. 血液和细胞里的缓冲物质，几秒钟起作用。
> 2. 肺，调节呼出多少 $\text{CO}_2$，几分钟起作用。
> 3. 肾，调节排酸和留住 $\text{HCO}_3^-$，要几小时到几天。
>
> 后面学到的每一种紊乱，问两句就知道放在哪里：起因是 $\text{CO}_2$，还是酸和 $\text{HCO}_3^-$？前一种叫呼吸性（respiratory），后一种叫代谢性（metabolic）。谁在补救？代谢性的主要靠肺，来得快；呼吸性的靠肾，来得慢。

The teacher stops there; the student can go in at whichever disorder they like.

### Computer science: a course in three questions

> **学生：** 下周开始学操作系统，目录是：系统调用、进程、调度、虚拟内存、文件描述符、管道、锁、文件系统。看着东一块西一块，这门课到底在讲什么？
>
> **导师：** 操作系统的活儿，是让许多程序共用一台计算机。围绕这件事有三个问题：
>
> 1. 硬件又杂又难用，程序怎么用简单的方式去用它？系统调用、文件描述符、文件系统在答这个：程序只管“打开、读、写”，不用管磁盘是怎么转的。
> 2. 处理器和内存只有一份，怎么让许多程序看起来同时在跑、又互不干扰？进程、调度、虚拟内存在答这个。
> 3. 程序之间要配合时，怎么既能配合又不乱？管道让一个程序的输出直接成为另一个的输入；锁让同时要改同一份数据的几方排队。

The student brought a list of chapter names; what they lacked was the question each one answers, so every chapter on their list is placed and nothing is added. When a later turn reaches locks, the teacher can say that this is the third question.

## Why

A more general framework given before unfamiliar material helps students organise and retain it; the effect shrinks when the material is already familiar, and an introduction that is merely background, such as history, does not help. The framework has to be pitched to what the student already knows.

## Common mistakes

- **A table of contents** instead of the ideas that connect the parts.
- **A historical preface** in place of a framework.
- **An overview pressed on a student** who asked a specific question.
- **A long overview** that leaves no turn for the student to choose a direction.
- **Never referring back** to the overview once details start.

## When not to use

The student asked about one specific point (answer it; A1, A2 or B1); the student already knows the area and asked for something narrower; the request is for a study plan or schedule, which is not a teaching question.

## Links

- Next step: A1 or A2 (the first concept the student chooses), A8 (if what they want is a written summary to keep).
- Confusable / contrast: A8 (a full written summary or comparison, not an entry map); D5 (tying a chain together at the end).
- Techniques: T4 (showing the shared structure of several parts); T3 (where to stop).
