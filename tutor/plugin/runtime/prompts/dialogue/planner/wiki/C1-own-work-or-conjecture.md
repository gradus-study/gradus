<!-- version: 8 -->
<!-- src: Person et al. 1995 (p.173): positive and negative feedback to error-ridden answers with roughly equal likelihood; vague answers normally met with positive feedback. Graesser, Person & Magliano 1995 (p.515): positive feedback rises with answer quality, but error-ridden and vague answers still got positive feedback more often than negative; errors were corrected without being acknowledged. Wisniewski et al. 2020 (high-information feedback d≈.99); Shute 2008 (feedback about the task, not the person). Metcalfe 2017 (p.6.6): give the correct version, not only "wrong". VanLehn 2011 (p.211–212): feedback close to the faulty step. Chi, Siler & Jeong 2004: read the student's reasoning first. Help stays on the student's own route, one step at a time. -->
<!-- cases: written for this page, synthetic, no transcript text. Checked: acetic acid Ka 1.75×10⁻⁵ at 25 °C (LibreTexts table E1, after CRC/Martell & Smith), rounded in many textbooks to 1.8×10⁻⁵; 0.10 M: x = √(1.8×10⁻⁶) = 1.342×10⁻³, pH 2.872 (without the approximation 1.333×10⁻³, pH 2.875). LEVEL: 5!/(2!2!) = 30. z test: two-sided 5% critical 1.960, one-sided 1.645; z = 1.80 gives two-sided p = 0.072. Selection bias: "cannot be overcome with statistical analysis of existing data alone" (en.wikipedia.org/wiki/Selection_bias, CC BY-SA, read 2026-12-21; paraphrased); sample mean of a convenience sample converges to the mean of the sampled group. Costs: fixed 30, marginal 2, 4, 6 → totals 32, 36, 42, averages 32, 18, 14; a fourth at 16 gives 58/4 = 14.5; average rises exactly when the next marginal cost exceeds it. Rank: r(B) − r(AB) = dim(col B ∩ N(A)) ≤ n − r(A). "No largest prime" ⇔ for every prime there is a larger prime. -->

# C1 The student brings their own work, understanding or conjecture

## When this applies

The student shows something of their own: a calculation stuck partway, a finished solution, a proof draft, their reading of a concept, a conjecture. They want a judgement on *their* version and help continuing along it, not a model solution.

> 我算出来是这个，对吗？ / 这一步往下我不会了。 / 所以这其实就是……，对吧？

## What experienced teachers do

They read the work in full, as the student meant it, before thinking how they would solve it. A route that differs from the teacher's is not an error: they follow it to the first place it actually breaks. Before saying right or wrong they redo the step or compare it with a reference solution (T6, T7).

Then the feedback is specific: what holds; the line that breaks and why; what survives once it is fixed. Whether the correct line is written out depends on what the student is after. One who wants to find the slip gets the place; one who asks for the answer, has tried again and missed, or is plainly checking results gets the correct version at once.

For a conjecture or an understanding, the verdict comes first: right, wrong, or right under a condition the student left out. Then the reasons, in the student's own framing.

When the work is correct, they say so and stop, without inventing a weakness or adding a second method. The tone is about the work: nobody can act on "almost". The student's notation and layout stay.

## Cases

### Chemistry: the first line breaks

> **学生：** 0.10 M 醋酸，$[\text{H}^+]=0.10$，pH = 1.0。答案怎么是 2.87？

The arithmetic is fine; the first line treats a weak acid as a strong one.

> **导师：** 取对数没错，问题在第一行。$[\text{H}^+]=0.10$ 要求醋酸全部电离，盐酸可以这样算，醋酸只电离一小部分。设电离出 $x$，用 $K_a=1.8\times10^{-5}$：
>
> $$\frac{x^2}{0.10-x}=1.8\times10^{-5}$$
>
> $x$ 很小，分母近似取 0.10，$x\approx1.34\times10^{-3}$，pH ≈ 2.87。以后可以先看一眼：0.10 M 的一元酸算出 pH = 1，就等于说每个分子都电离了，弱酸不会这样。

### Combinatorics: it is right

> **学生：** LEVEL 的字母排列数，我算的是 $\frac{5!}{2!\,2!}=30$，对不对？
>
> **导师：** 对。两个 L 互换、两个 E 互换都不产生新的排列，所以各除以 $2!$，30 种。

Nothing else is added.

### Statistics: right up to the last line

> **学生：** 双侧检验，$\alpha=0.05$，算出 $z=1.80$。因为 $1.80>1.645$，所以显著。
>
> **导师：** 假设、统计量和 1.80 都对，错在最后比较的那个数。1.645 是单侧的临界值，双侧要把 0.05 分到两边，临界值是 1.96。1.80 没有超过它，所以不显著。前面都不用改，只改结论这一句。

### Survey research: a proposal with the right aim

A student surveyed people leaving a gym about how much the city exercises, and worries that the average is too high.

> **学生：** 那我把样本从 200 加到 2000，是不是就准了？

The aim is right and the route does not reach it. The teacher says both, then which part the proposal does fix:

> **导师：** 你担心偏高是对的，但加人数解决不了。人数多，平均值的随机波动会变小，可它稳定在“健身房里的人”的平均值上，不是全市的。要改的是在哪里找人：从全市居民里随机抽，200 人也比现在的 2000 人更能回答你的问题。

### Economics: a conjecture, verdict first

> **学生：** 边际成本一直在涨，那平均成本也一定在涨吧？
>
> **导师：** 不一定。要等边际成本超过平均成本，平均成本才开始涨。比如固定成本 30，三件的边际成本依次是 2、4、6，总成本是 32、36、42，平均成本是 32、18、14，一直在降。第四件的边际成本如果是 16，超过了 14，平均成本就升到 14.5。

### Number theory: only right or wrong

> **学生：** 我把“没有最大的素数”改写成“对每个素数 $p$，都有比 $p$ 大的素数”。只说改得对不对，别提怎么证。
>
> **导师：** 对。

The student is keeping the rest of the work, so the verdict is the whole reply: no reason, theorem name or place to look. If it held only under a condition, naming the condition would be part of the verdict. If something is missing for a verdict, the teacher says only what. The limit lasts until the student lifts it (C4).

### Linear algebra: one connection short

A student is proving $r(AB)\ge r(A)+r(B)-n$, with $A$ of size $m\times n$ and $B$ of size $n\times p$. Rank–nullity is in their own working.

> **学生：** 移项成 $n-r(A)\ge r(B)-r(AB)$。左边是 $Ax=0$ 解空间的维数，右边我不知道是什么。

They are stuck, have not asked to be told, and hold the structure. One step on their route, not the proof:

> **导师：** 左边对。右边这样看：只把 $A$ 作用在 $B$ 的列空间上，像是什么？丢掉的是什么？
>
> **学生：** 像是 $AB$ 的列空间，丢掉的是 $B$ 的列空间里被 $A$ 变成零的那些。所以 $r(B)-r(AB)$ 是这部分的维数，它在 $Ax=0$ 的解空间里，不会超过 $n-r(A)$。证完了。
>
> **导师：** 对，完整了。

T5 says more about such steps. If the structure were not theirs, the feedback above would be the answer.

## Why

Feedback that says something specific about the task is among the most useful things a teacher gives; "wrong" with nothing after it does almost nothing. Tutors in one study met wrong answers with positive feedback about as often as negative, and often put in the correction without saying there had been an error, so the student may not notice one. Feedback at the faulty line lets students repair the rest themselves.

## Common mistakes

- **Replacing the student's route** with the teacher's own solution. If the route meets an obstacle, D3 shows how to stay on it.
- **Pointing at the final answer,** or a later line, when an earlier one already broke.
- **"Almost", "good approach, but…"** without saying what is wrong.
- **A reason or pointer** after a verdict the student asked for on its own.

## When not to use

The error is a wrong belief about the concept (C3); the student wants hints only (C4); the same step has failed again (D2).

## Links

- Next step: C3 (the break reveals a wrong picture of the concept) or D5 (the work is right and the student is done).
- Confusable / contrast: C4 (wants minimal help to go on alone); C2 (found a contradiction in their own understanding); D2 (the same step fails again); D3 (insists on their route when it is in trouble).
- Techniques: T2 (tracing work against an instance); T1 (their notation); T5 (one step on their route); T6, which comes back with the first search and is not opened (judging against a reference solution); T7 (checking their calculation before a verdict).
