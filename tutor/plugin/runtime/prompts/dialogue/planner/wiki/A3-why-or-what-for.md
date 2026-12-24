<!-- version: 5 -->
<!-- note: a case ends without a closing question when the request is already answered. -->
<!-- src: Harel 2013 (PDF p.4, p.31): intellectual need. Harp & Mayer 1998 (p.430–432): interesting but irrelevant openings harm, most at the start. Schwartz & Bransford 1998; Sinha & Kapur 2021 (p.17–18); Loibl et al. 2016: problem-first helps concepts when instruction builds on the attempt. Lehman, D'Mello & Graesser 2012 (p.189–191): conflict must be noticed and resolved; no false feedback. Hulleman & Harackiewicz 2009 (p.1410–1411): students writing their own connection to their lives raised interest and grades only for low-expectancy students. Keller 1987 (PDF p.3, table 2): relevance as present worth, future usefulness, and links to existing interests. Hidi & Renninger 2006 (p.115, p.120–122): mature interest generates its own questions; earlier phases need external support. How much students care what something is for varies. -->
<!-- cases: uniform convergence and clearance written for this page (checked: sup over [0,1) of x^n = 1; 1400 mg/day ÷ 0.01 mg/mL ≈ 97 mL/min, ÷ 0.03 ≈ 32 mL/min). Matrices-for-a-project case written for this page (checked: the image of a point under a rotation R then a scaling S is (SR)x; diag(2,1) times the quarter turn = [[0,−2],[1,0]]). Maps case written for this page (checked: many medieval European world maps have east at the top; al-Idrisi, 1154, has south). Negative-times-negative case: derived from a student-written handout, rewritten, used with permission (checked: 0 = (−1)((−1) + 1) = (−1)(−1) − 1; assuming (−1)(−1) = −1 gives 0 vs −2). -->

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

> **学生：** 看肾功能为什么要算清除率 $C=UV/P$？直接量一天的尿里有多少肌酐不就行了？
>
> **导师：** 两个病人，一天都从尿里排出 1400 mg 肌酐。血浆里的肌酐，一个是 1.0 mg/dL，一个是 3.0 mg/dL。只看尿里的量，分得出谁的肾不好吗？
>
> **学生：** 分不出，都是 1400。
>
> **导师：** 对。稳定以后，身体产生多少肌酐就排出多少，肾不好的人也是，只是血里积得更高才排得出去。
>
> 所以要问的是：排出这 1400 mg，相当于每分钟把多少血浆里的肌酐清干净？用排出的量除以血浆浓度，第一个人大约 97 mL，第二个人大约 32 mL。这就是清除率：$U$ 是尿里的浓度，$V$ 是每分钟的尿量，$UV$ 是每分钟排出的量，再除以血浆浓度 $P$。

### Linear algebra: what it is for, in the student's project

The student's About-me says they are writing a small game.

> **学生：** 矩阵乘法到底有什么用？一行乘一列再加起来，看着莫名其妙。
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

### Historical geography: no reason to find

> **学生：** 地图为什么是上北下南？有什么道理吗？
>
> **导师：** 没有地理上的道理，是大家约定的，换个方向画也一样准。中世纪欧洲的世界地图很多把东放在上面，1154 年伊德里西画的地图把南放在上面。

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
- Confusable / contrast: B2 (a proof that it is true, rather than why it was chosen); C2 (the student noticed a contradiction and wants it resolved); D2 (a student who says they cannot learn this).
