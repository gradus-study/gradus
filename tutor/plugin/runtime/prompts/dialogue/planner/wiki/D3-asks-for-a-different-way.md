<!-- version: 6 -->
<!-- Situation page; read-only for the planner; returned by open_page("D3"). -->
<!-- why how long a request lasts has two answers, as in planner core: a route holds for this topic, manner and notation until lifted. The links tell two refusals apart: a refused analogy goes to T8, while "no metaphors" does not refuse another representation (T4). A reply that answered a different question belongs here and not on D1: explaining the same content again misses the request a second time. -->
<!-- src: this turn's request ranks first. Merrill et al. 1992: human tutors let students follow their own path and step in where it leaves a workable one. Kalyuga et al. 2003: guidance a student does not need gets in the way. -->
<!-- cases: Game theory and discrete mathematics take only a situation and the teaching moves from a real class; problems, numbers and wording are new, nothing quoted or translated. Game theory: MIT OpenCourseWare 14.01SC, Jonathan Gruber, fall 2011, lecture 16, transcript p.7 (https://ocw.mit.edu/courses/14-01sc-principles-of-microeconomics-fall-2011/resources/lecture-16-oligopoly-i/, CC BY-NC-SA 4.0, found 2026-12-25); taken: a student asks whether a changed outcome would be the Nash equilibrium, the teacher first takes it as a misreading of the table and corrects that, the student says "no, I mean…", the teacher changes the table and works it; changed: the misreading is now the 12 years read as a total, all figures new; the source's following remark (no dominant strategy, so no equilibrium can be seen) is not used, since a game without a dominant strategy can still have an equilibrium. Checked: table (6,6) / (0,10) / (10,0) / (1,1) years: confessing is dominant, (confess, confess) the only pure equilibrium; with (12,12): best reply to confess is silence (10 < 12), to silence is confess (0 < 1); pure equilibria (confess, silent) and (silent, confess); all four profiles checked by program. Discrete mathematics: MIT OpenCourseWare 6.042J, Tom Leighton, fall 2010, lecture 2, transcript p.19–21 (https://ocw.mit.edu/courses/6-042j-mathematics-for-computer-science-fall-2010/resources/lecture-2-induction/, CC BY-NC-SA 4.0, found 2026-12-25); taken: the teacher takes up the induction route the student proposes and works it, the student points out that the induction hypothesis does not cover the case used, the teacher admits going too fast and strengthens the hypothesis so the route goes through; changed: the tiling problem replaced by prime factorisation, ordinary induction strengthened to strong induction, the second student and the later exchange left out. Checked: n + 1 composite gives n + 1 = ab with 2 ≤ a, b ≤ n; the hypothesis "every m with 2 ≤ m ≤ n factors" covers a and b; base n = 2 prime. Calculus, programming, linear algebra, statics and medicine: written for this page, synthetic, no transcript text (no real source found). Checked: ∫sin²x dx = (x − sin x cos x)/2 + C. Doubles: 0.1 = 0.1000000000000000055…, 0.2 = 0.2000000000000000111…, stored 0.3 = 0.2999999999999999888…, 0.1+0.2 prints 0.30000000000000004. [[1,0,1],[0,1,1]]: rank 2, null space spanned by (1,1,−1). Ropes at 30° and 60° to the horizontal are perpendicular: T1 = 50 N, T2 ≈ 86.6 N. ACE cough: "remains unresolved, but likely involves" bradykinin and substance P, which ACE degrades and which build up in the airway (ACCP guideline 2006, doi:10.1378/chest.129.1_suppl.169S, abstract read 2026-12-21). f differentiable with an extremum at an interior point has f' = 0 there; at an endpoint it need not. -->

# D3 Tells you how to explain, or is unhappy with how it was explained

## When this applies

The message is about *how* the last reply explained. The student may have understood the content perfectly well.

> 我问的不是这个。 / 不要打比方。 / 太长了。 / 别跳步。 / 用我的记号。 / 直接告诉我。 / 接着我的方法做。 / 换个角度讲。 / 先说为什么要这样。

In D1 the tutor has to find out what went wrong. Here the student has said it.

## What experienced teachers do

They do it, in this reply, from the first sentence. No defence of the last reply and no account of what will change; the changed reply is the answer.

What takes judgement is reading what was asked for. Words about form are often short for something exact. "Too long" is usually about padding, and the same student may write "don't skip steps" two turns later: both want every line to carry something. "Another angle" wants the result reached another way, not the old argument with a remark about the new view. "Motivation first" wants the problem that made the idea necessary, and a heading with that name does not supply it.

## Cases

### Game theory: the reply answered the question next door

The tutor had set out a prisoner's dilemma: if both confess, 6 years each; if one confesses and the other stays silent, the one who confessed goes free and the other gets 10 years; if both stay silent, 1 year each. Both confessing is the equilibrium.

> **学生：** 都坦白要是 12 年呢，均衡还在原来那里吗？

The tutor read 12 as the two sentences added up:

> **导师：** 是。12 年是两个人加起来，每人 6 年，就是表里的情形。不管对方怎么选，坦白都比沉默判得少，所以两人都坦白是均衡。
>
> **学生：** 我说的不是加起来，是每个人都判 12 年，表换一下。

The question was a "what if", and the first reply answered what the table already says. The teacher drops it without defending it, changes the table and works the student's version:

> **导师：** 明白了，那就改表重算：都坦白改成每人 12 年，其他不变。
>
> - 对方坦白时：你坦白判 12 年，沉默判 10 年，沉默更好。所以“两人都坦白”时，任何一个人单独改成沉默都能少判，它不再是均衡。
> - 对方沉默时：你坦白 0 年，沉默 1 年，坦白还是更好。
>
> 也就是说，最好的做法变成了跟对方反着来。一个坦白、一个沉默，这两种情形各是一个均衡：坦白的那个改成沉默，从 0 年变 1 年；沉默的那个改成坦白，从 10 年变 12 年，谁都不愿单独改。

### Calculus: only with these tools

The tutor integrated $\sin^2 x$ with the double-angle formula.

> **学生：** 二倍角先别用，我想就用分部积分。我做到 $-\sin x\cos x+\int\cos^2x\,dx$，好像又绕回来了。

The student has drawn the boundary and is one line from the end. The reply picks up their last line:

> **导师：** 绕回来正好能用。记原来的积分为 $I$，把你式子里的 $\cos^2x$ 换成 $1-\sin^2x$：
>
> $$I=-\sin x\cos x+x-I$$
>
> 把右边的 $I$ 移过来，$2I=x-\sin x\cos x$，所以 $I=\tfrac12(x-\sin x\cos x)+C$。

The shorter solution is not mentioned again. The student has seen it and chose this one.

### Discrete mathematics: their route meets an obstacle

The tutor proved that every integer $n\ge2$ is a product of primes by taking the smallest number that is not.

> **学生：** 我想用归纳法证，别换方法。

The tutor went along with it:

> **导师：** 好。$n=2$ 是质数，成立。假设 $n$ 能分解，看 $n+1$：它是质数就完了；不是质数，就写成 $n+1=ab$，$2\le a,b\le n$，由归纳假设 $a$ 和 $b$ 都能分解，乘起来就是 $n+1$ 的分解。
>
> **学生：** 等一下，假设只说了 $n$ 能分解。$a$ 和 $b$ 比 $n$ 小，又不一定等于 $n$，凭什么能用？

The student has found the line where it stops, and is right. Induction on "$n$ can be factored" alone does stall there, and a teacher in a hurry says "so use the other method". A better one says the last turn went too fast, then looks for the smallest change that keeps the student's route open, and says plainly what the change is and why it is needed:

> **导师：** 你说得对，这一步是我写快了，按刚才的假设推不出来。路不用换，假设得改强一点：假设从 2 到 $n$ 的每个数都能分解，再证 $n+1$。
>
> $n+1$ 不是质数时，$n+1=ab$，$a$ 和 $b$ 都在 2 到 $n$ 之间，正好落在新的假设里，各自能分解，乘起来就是 $n+1$ 的分解。$n=2$ 时新假设只说 2 能分解，仍然成立。

When a route cannot be saved, the teacher follows it to the exact line where it stops, shows why, and only then offers another. The student who asked to stay on it deserves to see that line.

### Programming: stop asking me

A student asked why `0.1 + 0.2 == 0.3` is false. The tutor asked what 0.1 looks like in binary, then asked again with a hint.

> **学生：** 别问了，直接讲。

> **导师：** 0.1 写成二进制是无限循环小数，0.2 也是。双精度只留 53 位二进制有效数字，存进去的已经是近似值，两个都比真值大一点点。加起来再舍入一次，得到 0.30000000000000004；而直接写 0.3，存的是最靠近它的数，比 0.3 小一点点。两边不是同一个数，所以比较结果是假。比较小数时，看差的绝对值是否小于一个很小的数，比如 $10^{-9}$。

The explanation is whole and ends when it ends. Closing with a small question about another pair of decimals would take back what was just agreed. A student who says "write it out and I will check it" gets the same treatment: the full text, laid out so that each line can be checked.

### Linear algebra: no comparisons, now or later

The tutor had called rank the amount of information in a matrix.

> **学生：** 不要打比方。秩到底是什么？
>
> **导师：** 秩是矩阵里线性无关的列最多能取几列，也就是列空间的维数。比如 $A=\begin{pmatrix}1&0&1\\0&1&1\end{pmatrix}$，第三列是前两列之和，前两列线性无关，所以秩是 2。

Three turns later, on something new:

> **学生：** 那零空间呢？
>
> **导师：** 零空间是满足 $Ax=0$ 的全部 $x$。$A$ 有 $n$ 列、秩为 $r$ 时，它的维数是 $n-r$。上面的 $A$ 是 $3-2=1$ 维，由 $(1,1,-1)$ 的所有倍数组成。

Nobody repeated the request, and nobody had to.

### Statics: the route the student named

A student has seen the tensions in two ropes found by components: a 100 N weight hangs from ropes at 30° and 60° to the horizontal.

> **学生：** 能不能用力的三角形来看？

> **导师：** 重物静止，三个力首尾相接正好围成一个三角形。两根绳子互相垂直，所以这个三角形有一个直角，正对着重力，100 N 就是斜边。两条直角边是两根绳的拉力：30° 那根是 $100\sin30^\circ=50$ N，60° 那根是 $100\cos30^\circ\approx86.6$ N。

The numbers are the ones the components gave, now read off a picture. The component equations are not written again.

### Medicine: shorter

A medical student asked why ACE inhibitors cause a dry cough and got three paragraphs.

> **学生：** 太长了，只说原因。
>
> **导师：** ACE 还负责分解缓激肽和 P 物质。它被抑制后，这两样东西在气道里堆积，刺激引起咳嗽。这是目前最主要的解释，还没有完全定论。

That is the whole turn. It is short, and still says how sure the explanation is.

## How long it lasts, and its one limit

A way of speaking or writing (no comparisons, my notation, short) lasts until the student lifts it. A route or a set of tools holds for this topic, and later where it still fits: the student who wanted integration by parts here has not sworn off the double-angle formula. The conversation, or the summary of its earlier turns, holds the record; the student should not have to say it twice.

Form never changes what is true. A short answer still carries the condition it depends on:

> **学生：** 可导函数在极值点导数一定是零吧？只说是或否。
>
> **导师：** 是，前提是极值点在区间内部。

## Why

This turn's request is the best evidence there is about what the student needs now. A reply that answered a different question leaves the real one open however good it is, and the student has to spend a turn asking again. Human tutors let students follow their own path and step in only where it stops being workable; guidance a student does not need, including a route they did not choose, gets in the way.

## Common mistakes

- **Explaining the previous reply,** or apologising for it at length.
- **The old route with a sentence about the new one** added on top.
- **A better method** offered to a student who has just said which one they want.
- **Complying once,** then drifting back.
- **Over-correcting:** dropping a needed step after "too long", padding after "more detail".
- **Treating it as confusion** and explaining the content again (D1).

## Links

- Next step: back to where the conversation was, often C1 (their own route goes on).
- Confusable / contrast: D1 (it did not get through, including a tool they have not learned); D4 (disputes a fact, not the form); C4 (wants less help, not a different explanation); A8 (wants a table or summary to keep).
- Techniques: T1 (the student's notation); T4 (another representation they already know; "no metaphors" does not refuse it); T8 (after "不要打比方", no analogy or figurative name until the student lifts it); T3 (whole or in steps).
