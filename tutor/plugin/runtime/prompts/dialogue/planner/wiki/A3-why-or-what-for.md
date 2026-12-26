<!-- version: 7 -->
<!-- note: a case ends without a closing question when the request is already answered. -->
<!-- src: Harel 2013 (PDF p.4, p.31): intellectual need. Harp & Mayer 1998 (p.430–432): interesting but irrelevant openings harm, most at the start. Schwartz & Bransford 1998; Sinha & Kapur 2021 (p.17–18); Loibl et al. 2016: problem-first helps concepts when instruction builds on the attempt. Lehman, D'Mello & Graesser 2012 (p.189–191): conflict must be noticed and resolved; no false feedback. Hulleman & Harackiewicz 2009 (p.1410–1411): students writing their own connection to their lives raised interest and grades only for low-expectancy students. Keller 1987 (PDF p.3, table 2): relevance as present worth, future usefulness, and links to existing interests. Hidi & Renninger 2006 (p.115, p.120–122): mature interest generates its own questions; earlier phases need external support. How much students care what something is for varies. -->
<!-- cases: Uniform convergence case written for this page (checked: sup over [0,1) of x^n = 1). Matrices-for-a-project case written for this page (checked: the image of a point under a rotation R then a scaling S is (SR)x; diag(2,1) times the quarter turn = [[0,−2],[1,0]]). Negative-times-negative case: derived from a student-written handout, rewritten, used with permission (checked: 0 = (−1)((−1) + 1) = (−1)(−1) − 1; assuming (−1)(−1) = −1 gives 0 vs −2). Matrix case: situation from Wikipedia Reference Desk, Mathematics, 2010 December 30, "matrices", CC BY-SA 4.0; situation only, wording new. Taken: a student asks why rows are multiplied into columns; one reply says that without composition of maps the rule looks unmotivated, another writes two substitutions, leaves the coefficients for the student to fill in, and says only that what comes out is matrix multiplication. Changed: coefficients new; the student's sign slip and its repair added (the real asker did not come back). Checked: u = x + 2y, v = 3x − y; p = 2u + v = 5x + 3y, q = u − v = −2x + 3y; [[2,1],[1,−1]][[1,2],[3,−1]] = [[5,3],[−2,3]]. Current-direction case: situation from Wikipedia Reference Desk, Language, 2019 December 17, "It's grim down North", CC BY-SA 4.0 (situation only), and the idea from S. P. Thompson, Elementary Lessons in Electricity and Magnetism, lesson 1 §7, that positive and negative were named by choice under an old theory (Thompson's year of death not yet checked; nothing translated). Taken: the reply says plainly that it is a convention; the asker accepts and asks whether everyone uses it; the next reply names a different convention in use. Changed: the asker's question was about maps, here it is about electric current; wording new. Checked: Franklin's naming of positive and negative charge in the mid eighteenth century; the electron identified in 1897; conventional current is the direction positive charge would move; electron-flow diagrams are used in some electronics training texts; in electrolytes positive ions do move with the current; holes in semiconductors carry current in the conventional direction. Clearance case: situation from Wikipedia Reference Desk, Science, 2007 October 16, "24 hr urine", CC BY-SA 4.0 (situation only), and order of moves from MIT OpenCourseWare HST.542J (Spring 2004), renal physiology notes p.15–16, CC BY-NC-SA 4.0 (moves only). Taken from the notes: ask how filtration could be measured, find a substance only filtered, set filtered amount equal to excreted amount, name clearance last. Taken from the desk: the asker's doubt that a timed urine collection is reliable, and the reply that it is a fair doubt and that blood creatinine is used to estimate in practice. Changed: numbers and wording new. Checked: inulin is freely filtered, neither reabsorbed nor secreted; GFR × P = U × V; 30 × 2 / 0.5 = 120 mL/min; creatinine is also secreted a little, so creatinine clearance overestimates GFR; incomplete collection is a common error; eGFR equations use serum creatinine with age and sex (CKD-EPI 2021). -->

# A3 Asks why it is this way, or what it is for

## When this applies

The student knows, or has just been shown, what something is, and asks for its reason.

> 为什么要这样定义？ / 这是规定，还是能推出来的？ / 这个式子是怎么想到的？ / 学这个有什么用？

Two different questions hide here, and students differ in which one they mean. One student wants the reason inside the subject; another wants to know what it does for them. About-me and the way the question is worded usually tell.

## Why it has this form

Teachers answer with the problem the definition or rule solves. A definition that looks arbitrary was usually chosen because a simpler one failed at something people needed; the answer shows that need and that failure, concretely, and then how the actual definition meets it. Where possible the student does part of it: a problem they can start with what they know but cannot finish, so the concept arrives as the answer to something they now want answered. The failure has to be real, never staged.

**When the student already holds the reason.** Sometimes the answer is a structure the student has already learned and has not yet connected to this thing: a student who knows linear maps asking why a yearly population count can be written as a matrix, or one who wrote the estimate themselves asking why the proof needs a condition. Judge that from what they have written or one question whose answer differs depending on whether they have it, not from whether they say they learned it. Then the teacher does not explain it outright; they put down one small step, such as the smallest instance written out, so the student makes the connection and can use it on something new (T5). If the student asked to be told, or the structure is not theirs, answer as above.

History belongs only when it *is* the problem. Where a convention is genuinely arbitrary, the teacher says so and names the other conventions the student may meet; a deep reason invented for an arbitrary choice teaches something false.

## What it is for

Teachers answer what was asked and no more: one use, preferably from the student's own field or project if About-me names one. Students who doubt they can learn the material gain most from seeing it connect to something they care about, and it helps when they say the connection in their own words. A student whose interest is already strong, who keeps asking follow-up questions for their own sake, does not need uses pressed on them.

## Cases

### Arithmetic: a rule or a result?

> **学生：** 负负得正，到底是规定的，还是能推出来的？
>
> **导师：** 能推出来，只用你早就在用的运算律：一个数乘 0 得 0，乘 1 不变，还有分配律。把 $(-1)$ 乘进括号：
>
> $$(-1)\big((-1)+1\big)=(-1)(-1)+(-1)\cdot1$$
>
> 左边括号里是 0，所以左边是 0。右边第二项是 $-1$。要让两边相等，$(-1)(-1)$ 只能是 1。
>
> **学生：** 那我硬要规定它等于 $-1$ 呢？
>
> **导师：** 那 $(-1)\big((-1)+1\big)$ 先算括号得 0，用分配律拆开却得 $(-1)+(-1)=-2$，分配律对负数就不成立了。负负得正，是为了让原来的运算律在有了负数以后照样能用。

The reason is the need that the rule meets. The second answer shows the simpler choice failing.

### Analysis: a second kind of convergence

> **学生：** 已经有逐点收敛了，为什么还要再定义一个一致收敛？
>
> **导师：** 看 $f_n(x)=x^n$，$x$ 在 $[0,1]$ 里。固定一个 $x$，$n$ 越来越大时极限是多少？
>
> **学生：** $x<1$ 时是 0，$x=1$ 时是 1。
>
> **导师：** 每个 $f_n$ 都连续，这个极限函数呢？
>
> **学生：** 在 1 那里跳了一下，不连续了。
>
> **导师：** 所以逐点收敛保不住连续性。原因是，不管 $n$ 多大，靠近 1 的地方总有 $x^n$ 还没降下来：在 $[0,1)$ 上，$x^n$ 和 0 的差距的上确界一直是 1。一致收敛就是要求整个区间上的差距一起变小：
>
> $$\sup_x|f_n(x)-f(x)|\to0$$
>
> 满足它，连续函数的极限就一定连续。

The student ran into the failure with what they already knew; the definition then arrived as what would have prevented it.

### Renal physiology: an odd quantity

> **学生：** 清除率 $C=UV/P$ 为什么要这么定义？尿里的量除以血里的浓度，看着很怪。
>
> **导师：** 先说它要回答的问题：两个肾每分钟从血浆里滤出多少液体，叫肾小球滤过率。这个量没法直接去量。
>
> 办法是找一种物质，能自由滤过，肾小管既不把它吸收回去，也不往尿里另外分泌，比如菊粉。那么每分钟滤进去多少，尿里就出来多少。滤进去的是滤过率乘血浆浓度 $P$，出来的是尿里浓度 $U$ 乘每分钟尿量 $V$：
>
> $$\text{滤过率}\times P=UV,\qquad\text{滤过率}=\frac{UV}{P}$$
>
> 比如 $U=30$ mg/mL，$V=2$ mL/min，$P=0.5$ mg/mL，滤过率是 120 mL/min。把 $UV/P$ 用在任何物质上，就叫它的清除率；只有像菊粉这样的物质，清除率才等于滤过率。临床上常用肌酐，它是身体自己产生的，但肾小管也分泌一点，算出来会略高。
>
> **学生：** 可是用肌酐就得收 24 小时的尿吧，中间漏收一次，数就偏了，那算出来的还能信吗？
>
> **导师：** 你担心得对，尿收不全是这个检查最常见的误差。所以平时多半不收尿，只抽血测肌酐，再按年龄、性别代进公式估算滤过率。$UV/P$ 说明的是这些估算到底在估什么。

The form of the definition comes out of the question it answers: equate what goes in with what comes out. The student's doubt was a fair one and was granted; inventing a defence of the test would have taught something false.

### Linear algebra: the student already holds the reason

Earlier in the session the student solved a system of equations by substituting one into another, without trouble.

> **学生：** 矩阵乘法为什么要一行乘一列再加起来？看着莫名其妙。
>
> **导师：** 你自己代一次就知道了。设 $u=x+2y$，$v=3x-y$，又有 $p=2u+v$，$q=u-v$。把 $p$、$q$ 直接用 $x$、$y$ 写出来：$p=\square x+\square y$，$q=\square x+\square y$。
>
> **学生：** $p=5x+3y$，$q=-2x+y$？
>
> **导师：** $p$ 对了。$q$ 里减 $v$ 的时候，$-y$ 也要变号。
>
> **学生：** 哦，$q=-2x+3y$。
>
> **导师：** 你填的四个数就是矩阵乘法：
>
> $$\begin{pmatrix}2&1\\1&-1\end{pmatrix}\begin{pmatrix}1&2\\3&-1\end{pmatrix}=\begin{pmatrix}5&3\\-2&3\end{pmatrix}$$
>
> 比如左上角的 5，是 $p$ 那一行 $(2,1)$ 乘 $x$ 那一列 $(1,3)$：$2\times1+1\times3$。一行乘一列，就是你刚才代进去再合并同类项。

The student could already substitute, so one small instance with blanks was enough for them to produce the rule; the slip in one sign was mended in a line, without taking the step back. Saying "composition of linear maps" would have named the reason without the student seeing it.

### Linear algebra: what it is for, in the student's project

The student's About-me says they are writing a small game.

> **学生：** 矩阵乘法到底有什么用？
>
> **导师：** 你的游戏里转一张图就要用它。图的一个角在 $(x,y)$，绕原点逆时针转 90°（纵轴朝上），新位置是 $(-y,x)$：
>
> $$\begin{pmatrix}0&-1\\1&0\end{pmatrix}\begin{pmatrix}x\\y\end{pmatrix}=\begin{pmatrix}-y\\x\end{pmatrix}$$
>
> 第一行乘这一列，算出新的横坐标；第二行乘这一列，算出新的纵坐标。四个角各算一次，图就转过去了。
>
> **学生：** 转完还要横着拉宽一倍，每个角就得算两遍？
>
> **导师：** 不用，先把两个矩阵乘成一个，每个角还是只算一遍。先做的转动写在右边：
>
> $$\begin{pmatrix}2&0\\0&1\end{pmatrix}\begin{pmatrix}0&-1\\1&0\end{pmatrix}=\begin{pmatrix}0&-2\\1&0\end{pmatrix}$$

One use, from the student's own project. A list of fields that use matrices would answer less.

### Electricity: no reason to find

> **学生：** 电流为什么规定成和电子走的方向相反？有什么道理吗？
>
> **导师：** 没有物理上的道理，是约定。十八世纪给两种电荷起名字时，哪一种叫“正”，是按当时一种后来被放弃的理论定的，电流的方向就定成正电荷走的方向。一百多年后才发现，导线里真正在动的电子带的是负电，那时约定已经用开了，就没改。
>
> **学生：** 那是不是所有的书都这么画？
>
> **导师：** 大多数是。有些电子技术的教材按电子流的方向画箭头，看图时先看它用的是哪一种。另外，电解液里的正离子确实顺着电流方向走，半导体里的空穴也是，所以约定的方向并不总是和真正在动的东西相反。

The convention is said to be one, its origin is the one piece of history that explains it, and when the student asked whether everyone uses it, the other convention they may meet was named.

## Why

A concept met as the answer to a problem is understood and remembered better than one presented as given, but only if the student notices the problem and it gets resolved. Background that does not explain the choice distracts, most of all at the start. Relevance helps most for students who expect to struggle, and least for those already engaged.

## Common mistakes

- **Anecdote instead of reason**: names, dates and stories that do not explain the form.
- **A scene or story** as a hook instead of the concept's own problem.
- **Asking the student to guess the purpose,** with nothing to work on.
- **A deep reason invented** for an arbitrary convention.
- **A list of applications** for a student who asked why, not what for.

## When not to use

The student asked what the thing is (A1, A2) or wants it proved (B2).

## Links

- Next step: back to where the conversation was; A1 or A2 if the answer opens a new concept.
- Techniques: T5 (one or two steps toward the reason, when the student already holds it).
- Confusable / contrast: B2 (a proof that it is true, rather than why it was chosen); C1 (after steps of their own, the student asks how the derivation goes on, not the reason for something in it; a reason asked for there is explained here, by default in full); C2 (the student noticed a contradiction and wants it resolved); D2 (a student who says they cannot learn this).
