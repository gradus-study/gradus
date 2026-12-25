<!-- version: 6 -->
<!-- src: VanLehn et al. 2003 (p.246): explanations just deep enough to go on were more effective than deeper ones. Chi, Siler & Jeong 2004 (p.383): tutors judge understanding from their own perspective and assume more than students have. Wittwer & Renkl 2008 (p.52–53, reporting Wittwer, Nückles & Renkl): tutors led to overestimate the student, and tutors led to underestimate, both gave explanations from which less was learned. Hinds 1999; Nathan & Petrosino 2003: experts misjudge novice difficulty. Ahtisham et al. 2026 (PDF p.11, observational): turns that only check understanding are followed by the lowest recovery (7.9–13.6%). -->
<!-- cases: all but the diuretic case written for this page, synthetic, no transcript text. Checked: 105/1.05 = 100, 105/1.08 = 97.22. f(y) = 12y² − y³ on [0,12], f' = 3y(8 − y), max 256 at y = 8, ends 0. Competitive inhibition with [I] = Ki doubles apparent Km; Km = 1: v/Vmax = 0.50 → 0.33 at [S] = 1, 0.990 → 0.980 at [S] = 100. E[Σ(Xi − X̄)²] = nσ² − σ². Signals and differential-equations cases: problems written for this page; the situations follow the transcripts of MIT OpenCourseWare 6.046J (Spring 2015) Recitation 1 and 2.003SC (Fall 2011) Recitation 11, taking only the situation and the teaching moves; no sentence quoted or translated, though the request to go over it again and the admission of skipped steps are part of the situation; the student in the second recitation did say what was unclear, the one here does not (CC BY-NC-SA 4.0, read 2026-12-25). Checked: a^n u[n] * u[n] = Σ_{k=0}^{n} a^k = (1 − a^{n+1})/(1 − a) for n ≥ 0, 0 for n < 0; n = 0: 1 = (1 − a)/(1 − a); n = 1: 1 + a = (1 − a²)/(1 − a); a = 1/2, n = 2: 1 + 0.5 + 0.25 = 1.75 = (1 − 1/8)/(1/2). 1/((s+1)(s+2)) = 1/(s+1) − 1/(s+2) (A + B = 0, 2A + B = 1). (s+5)/((s+1)(s+3)) = 2/(s+1) − 1/(s+3): A + B = 1, 3A + B = 5; cover-up at s = −1 gives 4/2 = 2, at s = −3 gives 2/(−2) = −1; 2(s+3) − (s+1) = s + 5; inverse 2e^{−t} − e^{−3t}. Checked by hand. Physiology: loop diuretics block NKCC2, which sits in the thick ascending limb; ENaC takes up Na+ in the late distal convoluted tubule, connecting tubule and collecting duct, and that uptake drives K+ excretion; ENaC blockers abolish the K+ loss in rats (2021, PMC7788322, CC BY 4.0, full text read 2026-12-21; paraphrased). Lumen-negative charge, exit through ROMK and BK, and the added effect of aldosterone after volume loss: renal potassium reviews (PMC4455213, PMC3074996; read only as search extracts). Higher tubular flow also raises K+ secretion; left out of the student reply. Competitive inhibition raises Km and leaves Vmax: en.wikipedia.org/wiki/Enzyme_kinetics and /Enzyme_inhibitor (CC BY-SA, read 2026-12-21). Irreversible inhibitors lower Vmax: Biology LibreTexts, Irvine Valley College Biot274, ch. 8 (CC BY-NC, facts only, nothing quoted). -->

# D1 The student did not follow

## When this applies

The last explanation did not land. The student says so, asks about one word or one step of it, or answers in a way that shows a missing piece.

> 没懂。 / 这是什么意思？ / 这一步怎么来的？ / 我没学过这个。 / ？

## What experienced teachers do

They take the message as news about their own last turn. Before writing anything they reread that turn as this student: which words has this student never used, which line rests on something unsaid, was it an answer to what they asked?

The student's words usually point at the place. A quoted line means that line. "We haven't learned that" names the tool to do without. A "but isn't it…?" added to "I don't get it" shows the picture they are working from, and is worth more than the complaint. When every step was fine and they ask what it was all for, no step needs explaining again.

Then they repair that one place and stop when the student can go on. What landed is left alone.

The repair comes closer to what the student already has. Often that means numbers, or the one line between two lines. When the trouble was a loose word of the tutor's own ("fairly stable", "basically the same"), it means a definition: for that student the exact statement is the clearer one.

## Cases

### Finance: one word was carrying the explanation

A student asked why bond prices fall when interest rates rise. The tutor said the future payments are discounted more heavily.

> **学生：** 贴现是什么？

One word, but the whole answer stood on it. Defining it and stopping would leave the student to rebuild the rest, so the definition runs straight into the original question:

> **导师：** 贴现就是把将来的一笔钱折算成今天值多少。一年后付 105 元的债券，市场利率是 5% 时，今天存 100 元一年后也变成 105 元，所以它今天值 105 ÷ 1.05 = 100 元。利率升到 8%，同样的 105 元今天只值 105 ÷ 1.08 ≈ 97.2 元。将来付的钱没变，折算时除的数变大了，价格就跌了。

### Signals: going over it again shows where

The tutor had computed a convolution in one line.

> **导师：** $a^n u[n]$ 与 $u[n]$ 卷积：$y[n]=\sum_{k=-\infty}^{\infty}a^k u[k]\,u[n-k]=\sum_{k=0}^{n}a^k=\dfrac{1-a^{n+1}}{1-a}$（$n\ge 0$，$a\ne 1$）。
>
> **学生：** 能再讲一遍吗？

Nothing in the message points at a place, and the whole turn was that one line. The teacher goes over the same line again, one step at a time, with every formula kept:

> **导师：** 拆开一步一步写。卷积是把 $x[k]\,h[n-k]$ 对所有 $k$ 加起来，这里 $x[k]=a^k u[k]$，$h[n-k]=u[n-k]$。
>
> 1. $y[n]=\sum_{k=-\infty}^{\infty}a^k u[k]\,u[n-k]$。
> 2. 只有两个阶跃都等于 1 的项留下，$n\ge 0$ 时剩下 $k=0$ 到 $k=n$：$y[n]=\sum_{k=0}^{n}a^k$。
> 3. 等比数列求和，$a\ne 1$ 时是 $\dfrac{1-a^{n+1}}{1-a}$。
>
> **学生：** 第 2 步，下限是 0 我懂，上限为什么是 $n$？

Laid out step by step, the turn gave the student a line to point at. The teacher fills in that line and leaves the rest:

> **导师：** 看 $u[n-k]$。它只在 $n-k\ge 0$，也就是 $k\le n$ 时等于 1；$k$ 再大，这一项就是 0。比如 $n=2$，$k=3$ 时是 $u[-1]=0$，只剩 $k=0,1,2$，$y[2]=1+a+a^2$。取 $a=\tfrac12$，是 $1.75$，代进公式 $\dfrac{1-1/8}{1/2}=1.75$，对得上。$n<0$ 时没有 $k$ 能同时满足 $k\ge 0$ 和 $k\le n$，所以 $y[n]=0$。

### Calculus: a tool the student does not have

A student wants the largest value of $xy^2$ with $x+y=12$, both non-negative. The tutor used Lagrange multipliers.

> **学生：** 拉格朗日乘数我们没学过。

A quick gloss of the multiplier, followed by the same solution, would still rest on it. The student can differentiate a function of one variable, and that is enough here:

> **导师：** 不用它也能做。由 $x=12-y$，要求最大的就是 $f(y)=(12-y)y^2=12y^2-y^3$，$0\le y\le 12$。$f'(y)=24y-3y^2=3y(8-y)$，在 $y=8$ 处由正变负，所以 $y=8$、$x=4$ 时最大，值是 $4\times 64=256$。

If the tool cannot be avoided, the teacher says so and builds just the part this step uses.

### Biochemistry: the student says what they are picturing

The tutor said that a competitive inhibitor raises $K_m$ and leaves $V_{max}$ unchanged, because it competes with the substrate for the same site.

> **学生：** 没懂。活性中心不是被它占掉一部分了吗，$V_{max}$ 怎么会不变？

The second sentence is the diagnosis. The student pictures a fixed share of the enzyme out of action, and with that picture the objection is right. What was never said is that the share depends on how much substrate there is.

> **导师：** 占掉多少不是固定的。抑制剂和酶的结合是可逆的，底物越多，活性中心越多地被底物占着。设 $K_m=1$ mM，加入的抑制剂让表观 $K_m$ 变成 2 mM。底物是 1 mM 时，速率从 $V_{max}$ 的 50% 降到 33%；底物加到 100 mM，是 99% 对 98%，几乎看不出差别。$V_{max}$ 说的是底物多到极限时的速率，所以不变。如果抑制剂占住以后就不再放开，也就是不可逆抑制（irreversible inhibition），那才是你想的情形，$V_{max}$ 会下降。

### Physiology: an answer that assumed the map

A medical student asked why loop diuretics cause low potassium. The tutor answered in one dense paragraph: more sodium delivered distally, ENaC in principal cells, a lumen-negative potential, ROMK secretion, plus aldosterone.

> **学生：** 完全跟不上。

The mechanism was correct. The student's own messages never mention a segment of the nephron, so "distal" and "principal cells" pointed at nothing. The map comes first, then the chain, one link per line:

> **导师：** 先看尿液经过的顺序：近端小管、髓袢（后半段叫升支粗段）、远曲小管、集合管。袢利尿剂作用在升支粗段。尿里的钾主要是在更后面排进去的，从远曲小管末段到集合管，下面就叫它远端。
>
> 1. 药物挡住升支粗段对钠的重吸收。
> 2. 更多的钠流到远端。
> 3. 远端把多出来的钠吸收回去一部分，钠带正电，管腔里就更负。
> 4. 管腔更负，细胞里带正电的钾就更多地流到尿里，血钾下降。
>
> 另外，利尿使血容量减少，醛固酮升高，它也促进远端吸钠、排钾，方向相同。

The channel names wait until the student has the chain.

### Statistics: every step was clear, the point was not

The tutor derived $E\big[\sum(X_i-\bar X)^2\big]=(n-1)\sigma^2$ over half a screen.

> **学生：** 每一步我都看得懂，可是推了半天到底要说明什么？

Another pass through the algebra would answer a question nobody asked. The teacher states the aim, then what each part was doing for it:

> **导师：** 要说明的是：为什么样本方差除以 $n-1$，而不是 $n$。我们不知道 $\mu$，只能用 $\bar X$ 代替，算出来的离差平方和会偏小，推导算的就是小了多少。前半段得到 $\sum(X_i-\mu)^2=\sum(X_i-\bar X)^2+n(\bar X-\mu)^2$，小的就是最后这一项。后半段取平均，左边是 $n\sigma^2$，最后一项是 $\sigma^2$，中间只剩 $(n-1)\sigma^2$。所以除以 $n-1$，平均起来才正好是 $\sigma^2$。

### Differential equations: the first answer missed

A student had two inverse Laplace transforms to find. The tutor did the first in one line.

> **导师：** $F(s)=\dfrac{1}{(s+1)(s+2)}=\dfrac{1}{s+1}-\dfrac{1}{s+2}$，所以 $f(t)=e^{-t}-e^{-2t}$。
>
> **学生：** 没懂。

The tutor guessed it was the last step:

> **导师：** 查表，$\dfrac{1}{s+a}$ 的反变换是 $e^{-at}$，两项各自反变换再相减就行。
>
> **学生：** 我还是没懂。

The second message says no more than the first, except that the guess was wrong. The place that stopped the student has not been touched yet, so this is still the first repair of it. Reread, the first turn wrote the split as if it were obvious: no unknowns, nothing about how to find them. The teacher says so, and works the second exercise from the start with the split written out:

> **导师：** 是我刚才跳了几步，拆分怎么来的一句都没写。用第二题从头做一遍：$G(s)=\dfrac{s+5}{(s+1)(s+3)}$。
>
> 1. 分母是两个不同的一次因式，用部分分式展开，设 $G(s)=\dfrac{A}{s+1}+\dfrac{B}{s+3}$，$A$、$B$ 是待定的数。
> 2. 右边通分是 $\dfrac{A(s+3)+B(s+1)}{(s+1)(s+3)}$。分母相同，分子也要相同：$s+5=A(s+3)+B(s+1)$。
> 3. 右边展开是 $(A+B)s+(3A+B)$，两边对比：$A+B=1$，$3A+B=5$。
> 4. 两式相减，$2A=4$，所以 $A=2$，$B=-1$。
> 5. $G(s)=\dfrac{2}{s+1}-\dfrac{1}{s+3}$，逐项查表：$g(t)=2e^{-t}-e^{-3t}$。
>
> 验算：$\dfrac{2(s+3)-(s+1)}{(s+1)(s+3)}=\dfrac{s+5}{(s+1)(s+3)}$。第一题也是这样设、这样解，得 $A=1$，$B=-1$。

## How it varies

- **What they could not read was the tutor's question.** Say the thing it was after. The same question with its terms explained is still a test, now a longer one.
- **They let it go** ("never mind that for now"). Then the teacher does too, unless what follows rests on it, and says so if it does.
- **A student with little behind them** often sends only "？". One cause, repaired with the smallest instance, is worth more than a list of everything that might be missing.
- **A student who writes formally** and asks what a word means wants the definition with its conditions, not a picture of it.

## Why

Explanations help when they fit what the student has. Tutors judge that from their own side and assume too much; those who assume too little do no better. Explanations just deep enough to go on have worked better than deeper ones. Because the misjudgement starts on the tutor's side, a "did not follow" most often points at the last turn itself: off the question, a skipped step, too dense with symbols. Those are faults of the turn, which rereading it can find.

## Common mistakes

- **"Which part?"** with nothing to choose from.
- **A metaphor** in place of the missing line.
- **A repair that brings its own new terms.**
- **"Is it clear now?"** or a small exercise at the end. The student who is still lost will say so.

## Links

- Next step: back to where the conversation was, often C1 (their own work) or B2 (a derivation in progress).
- Confusable / contrast: D2 (a second failure on the same point, or giving up); D3 (followed it, wants it another way, or the reply answered a different question); C3 (states the wrong picture as a fact instead of asking about it); A1 (everything is new, not one place).
- Techniques: T1 (introducing the name or symbol that was missing); T2 (going to an instance and back); T3 (how much to put in the repair).
