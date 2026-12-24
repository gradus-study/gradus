<!-- version: 3 -->
<!-- src: Mathan & Koedinger 2005 (p.257, p.264–265): allowing reasonable errors and guiding students to detect and correct them improved problem solving, conceptual understanding, transfer and retention; pure delay can lead to floundering. Metcalfe 2017 (p.6.5–6.7): for university students immediate and delayed feedback work equally; guessing helps only when grounded. VanLehn 2011 (p.211–212). Aleven et al. 2003 (p.303): instrumental vs executive help. Renkl 2003; Kalyuga 2003; Catrambone 1998: worked example, then fading. This turn's explicit request ranks first. -->
<!-- cases: written for this page, synthetic, no transcript text. Checked: range R = 2v² sinθ cosθ/g = v² sin2θ/g; the student's 2v² sinθ/g gives 2v²/g at 90°. d/dx(x ln x + x) = ln x + 2; d/dx(x ln x − x) = ln x. MnO₄⁻ + 5Fe²⁺ + 8H⁺ → Mn²⁺ + 5Fe³⁺ + 4H₂O, charge +17 each side; 1:1 attempt +9 vs +5. 17 = 3·5+2, 5 = 2·2+1, 1 = 7·5 − 2·17; 23 = 3·7+2, 7 = 3·2+1, 1 = 10·7 − 3·23. Compactness case: a sequence in [0,1] has a convergent subsequence with limit in [0,1]. -->

# C4 The student wants to work it out themselves

## When this applies

The student wants to do it, with little or no help. The message may say so, or an earlier turn or About-me did and nothing since has changed it.

> 别告诉我答案。 / 给一点提示就行。 / 我先自己试。 / 别提用哪个定理。 / 我自己找错在哪。

## What experienced teachers do

They give the least help that lets the student move, a direction or a principle without the step itself, and then stay out of the way until the student comes back.

**What counts as a hint.** A theorem's name, a symbol singled out, a sketch, "look first at…": each points the way as much as a sentence does. So does a question, when it names the tool. What the student has ruled out is ruled out in all these forms.

**The limit lasts.** It holds until the student widens it, and a later question on the same problem does not reset it. The conversation shows it, or the summary of its earlier turns.

**A way to check.** The most useful thing for this student is a check they can run themselves. Many errors are reasonable ones, and finding them is part of the learning. So when the work contains one and the student wants to hunt for it, a good teacher gives a check that will expose it rather than the place:

- **Special and limiting cases:** does the formula give the obvious answer when a parameter is 0, very large, or at a symmetric value?
- **Units and dimensions.**
- **Reversing the operation:** differentiate an integral, substitute a solution back, multiply out a factorisation.
- **Conservation:** atoms and charge in a chemical equation, energy, probability summing to 1.
- **Size:** is the magnitude plausible?

A student who asked only whether it is right gets only that (C1).

If the check does not lead them to the error, the teacher says where it is. If they are stuck rather than wrong, they get one hint; when it fails, the teacher may ask whether they want the step shown or another hint, since this student may prefer either.

**When they cannot start.** Wanting to do it is not the same as having something to try. Guessing with no grounds teaches nothing, so the teacher works one example, naming what each step is for, and hands the steps of the next one back, the last first, so the student is soon doing the whole thing. If a handed-back step fails after a hint, the teacher does that step and hands back the next.

## Cases

### Physics: a check instead of a correction

A student is deriving the range of a projectile on level ground and does not want the answer. The teacher suggested finding the time of flight from the vertical motion.

> **学生：** 我得到 $R=\dfrac{2v^2\sin\theta}{g}$。先别说哪里错，给我个办法自己查。
>
> **导师：** 试一个你不用算就知道射程的角度：竖直往上抛。
>
> **学生：** $\theta=90^\circ$ 应该落回原地，$R=0$，可我的式子给出 $2v^2/g$……水平速度我直接写成了 $v$，应该是 $v\cos\theta$。所以 $R=\dfrac{2v^2\sin\theta\cos\theta}{g}$，90° 是 0，0° 也是 0。
>
> **导师：** 对。

The teacher named an angle, not the missing factor. The student now has a test to use on the next formula too.

### Calculus: two requests that look alike

> **学生：** $\int \ln x\,dx = x\ln x + x + C$，只告诉我对不对。
>
> **导师：** 不对。

That is all this student asked for. Another sends the same line with a different wish:

> **学生：** $\int \ln x\,dx = x\ln x + x + C$，答案好像对不上，我想自己找出来。
>
> **导师：** 把右边求导，和 $\ln x$ 比一比。
>
> **学生：** 得到 $\ln x+2$，多了 2。后一项应该是 $-x$。

### Chemistry: told only when it is done

> **学生：** 酸性条件下高锰酸根氧化亚铁离子，我自己配，配好了你告诉我就行：$\text{MnO}_4^-+\text{Fe}^{2+}+8\text{H}^+\to\text{Mn}^{2+}+\text{Fe}^{3+}+4\text{H}_2\text{O}$
>
> **导师：** 还没有配好。
>
> **学生：** 原子数都对啊。给个办法让我查。
>
> **导师：** 数一数两边的总电荷。
>
> **学生：** 左边 +9，右边 +5。锰得 5 个电子，一个铁只给 1 个，所以要 5 个铁：$\text{MnO}_4^-+5\text{Fe}^{2+}+8\text{H}^+\to\text{Mn}^{2+}+5\text{Fe}^{3+}+4\text{H}_2\text{O}$，两边都是 +17。
>
> **导师：** 配好了。

The charge came up when the student asked for a way to check, not before.

### Analysis: a limit set earlier

Several turns ago the student wrote that they wanted no mention of which theorem to use. Now they ask about one line:

> **学生：** 我从 $[0,1]$ 里取了一列点，想说它有一个子列收敛到 $[0,1]$ 里的点。这句能直接用吗？
>
> **导师：** 能用，它是对的。你的证明里写一句依据就行。

A reply that supplied the name of the result, even in brackets, would have broken the limit.

### Number theory: no first move yet

> **学生：** 我想自己学会把 1 写成 17 和 5 的组合，可是不知道从哪下手。

There is nothing here for a hint to work on. One example is done in full, with each part's purpose named:

> **导师：** 先做一个完整的。第一步，一直做带余除法，直到余数是 1：$17=3\times5+2$，$5=2\times2+1$。第二步，从最后一式倒着代回去，把余数换掉：$1=5-2\times2=5-2\times(17-3\times5)=7\times5-2\times17$。
>
> 换成 23 和 7，除法我写好：$23=3\times7+2$，$7=3\times2+1$。倒着代回去这一步你来。
>
> **学生：** $1=7-3\times2=7-3\times(23-3\times7)=10\times7-3\times23$，$70-69=1$。
>
> **导师：** 对。下一对数两步都归你。

## Why

In a study of tutoring software, letting students make reasonable errors and guiding them to find and repair them gave better problem solving, understanding, transfer and retention than flagging each error at once. What mattered was learning to detect one's own mistakes, not the delay; delay without guidance leads to floundering.

## Common mistakes

- **Giving the step** when the student asked for a hint.
- **A hint by another route** than the one the student ruled out.
- **Forgetting the limit** a few turns later.
- **Pointing at the error** when the student wanted to look for it, or adding a check when they only wanted a verdict.
- **Hints so vague** they give the student nothing to do.
- **Leaving a student to flounder** after a check and a hint have both failed.
- **Overriding the request** because a worked example would be faster.

## When not to use

The student asked to be told (B1); is frustrated or giving up (D2); or wants their attempt judged, with no wish to limit the help (C1).

## Links

- Next step: C1 (the student brings back their work).
- Confusable / contrast: B1 (wants the answer itself); A5 (wants only what the task needs); D2 (is giving up).
- Techniques: T3 (how much to hand back per turn).
