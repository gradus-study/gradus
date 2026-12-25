<!-- version: 7 -->
<!-- src: VanLehn et al. 2003 (p.246): explanations just deep enough to go on were more effective than deeper ones. Chi, Siler & Jeong 2004 (p.383): tutors judge understanding from their own perspective and assume more than students have. Wittwer & Renkl 2008 (p.52–53, reporting Wittwer, Nückles & Renkl): tutors led to overestimate the student, and tutors led to underestimate, both gave explanations from which less was learned. Hinds 1999; Nathan & Petrosino 2003: experts misjudge novice difficulty. Ahtisham et al. 2026 (PDF p.11, observational): turns that only check understanding are followed by the lowest recovery (7.9–13.6%). -->
<!-- cases: Signals and differential-equations cases: problems written for this page; the situations follow the transcripts of MIT OpenCourseWare 6.046J (Spring 2015) Recitation 1 and 2.003SC (Fall 2011) Recitation 11, taking only the situation and the teaching moves; no sentence quoted or translated, though the request to go over it again and the admission of skipped steps are part of the situation; the student in the second recitation did say what was unclear, the one here does not (CC BY-NC-SA 4.0, read 2026-12-25). Checked: a^n u[n] * u[n] = Σ_{k=0}^{n} a^k = (1 − a^{n+1})/(1 − a) for n ≥ 0, 0 for n < 0; n = 0: 1 = (1 − a)/(1 − a); n = 1: 1 + a = (1 − a²)/(1 − a); a = 1/2, n = 2: 1 + 0.5 + 0.25 = 1.75 = (1 − 1/8)/(1/2). 1/((s+1)(s+2)) = 1/(s+1) − 1/(s+2) (A + B = 0, 2A + B = 1). (s+5)/((s+1)(s+3)) = 2/(s+1) − 1/(s+3): A + B = 1, 3A + B = 5; cover-up at s = −1 gives 4/2 = 2, at s = −3 gives 2/(−2) = −1; 2(s+3) − (s+1) = s + 5; inverse 2e^{−t} − e^{−3t}. Checked by hand. The other five also take only a situation and the teaching moves from a real class; problems, numbers and wording are new, nothing quoted or translated. Economics: MIT OpenCourseWare 14.01SC, Jonathan Gruber, fall 2011, lecture 22, transcript p.9 (https://ocw.mit.edu/courses/14-01sc-principles-of-microeconomics-fall-2011/, CC BY-NC-SA 4.0, found 2026-12-25); taken: midway through whether an education pays, "what is the discount rate?", a one-line definition placed in the sum being done, what the rate is for this student (the return elsewhere, or the borrowing rate), then the answer to the first question; changed: a paid course instead of college, all figures. Checked: 10000/1.05 = 9523.8 > 9000; 10000/1.12 = 8928.6 < 9000. Algorithms: MIT OpenCourseWare 7.012, fall 2004, lecture 28, transcript p.6 (https://ocw.mit.edu/courses/7-012-introduction-to-biology-fall-2004/, CC BY-NC-SA 4.0, found 2026-12-25); taken: a student says something used was never covered, the teacher takes the gap as theirs and builds from what the student has, then returns to the point; changed: the source fills in a missing term (growth cone); here the named tool is the master theorem and the result is rebuilt without it, by unrolling the recursion. Checked: T(n) = 2T(n/2) + n, T(1) = 1, n a power of 2: each of log₂n levels costs n, plus n leaves, T(n) = n log₂n + n; T(2) = 4, T(4) = 12, T(8) = 32 = 8·3 + 8, also by program up to n = 1024. Molecular biology: MIT OpenCourseWare 7.01SC, fall 2011, "Constructing and Screening a Recombinant DNA Library", transcript p.8–9 (https://ocw.mit.edu/courses/7-01sc-fundamentals-of-biology-fall-2011/, CC BY-NC-SA 4.0, found 2026-12-25); taken: "why does the strain that grows have ARG1?", a first answer about the library as a whole that misses, the teacher asks the student to finish their sentence, then makes clear "ARG1" meant the working copy; changed: wording, the student's unfinished sentence written out, the gene count left out. Checked: an arg1 mutant cannot make arginine; complementation with a genomic plasmid library on medium without arginine selects cells whose plasmid carries a working ARG1; the chromosomal copy stays mutant. Chemistry: Open Yale Courses, Michael McBride, CHEM 125a, fall 2008, lecture 14 (https://oyc.yale.edu/chemistry/chem-125a/lecture-14, CC BY-NC-SA 3.0, found 2026-12-25); taken: after a quick account of the shapes of BH3 and NH3 a student asks to hear again the two competing considerations for nitrogen, and the teacher rebuilds it frame first (lowest total energy), then each side, then the compromise; changed: wording, the student's request rephrased, the methyl radical and the turn to another student left out. Checked: BH3 trigonal planar; NH3 pyramidal, H–N–H about 107°; 2s lies below 2p, a lone pair is more stable with more s character, in the planar form it would be pure p. Finance: MIT OpenCourseWare 15.401, Andrew Lo, fall 2008, "Equities", transcript p.19–20 (https://ocw.mit.edu/courses/15-401-finance-theory-i-fall-2008/, CC BY-NC-SA 4.0, found 2026-12-25); taken: "is r > g just a mathematical condition?", the teacher says what it means, the student offers a counterexample from current conditions, the teacher answers that the formula is about forever; changed: inflation replaced by a fast-growing firm, figures new. Checked: P = D/(r − g) = 5/0.05 = 100; the term D(1+g)^{t−1}/(1+r)^t does not shrink when g ≥ r, so the sum diverges; series summed numerically to 100.0; two-stage valuation for a period of high growth is the standard textbook remedy. -->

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

### Economics: one term was carrying the explanation

A student asked whether a 9000-yuan course is worth it if it raises their pay by 10000 yuan next year. The tutor said it depends on the discount rate.

> **学生：** 贴现率是什么？

One term, but the whole answer stood on it. Defining it and stopping would leave the student to rebuild the rest, so the definition goes into the sum being done, then into what the rate is for this student, then back to the question:

> **导师：** 贴现率就是把明年的钱折算成今天时用的利率 $r$：今天的 1 元一年后变成 $1+r$ 元，所以明年的 10000 元今天值 $10000/(1+r)$ 元。
>
> 对你来说，$r$ 是这 9000 元不花在课上能拿到的回报。钱是自己的，就看存起来或者别的用处能挣多少；要借钱交学费，就是借款的利率。
>
> 回到你的问题：$r=5\%$ 时，明年的 10000 元今天值约 9524 元，比 9000 多，值得；$r=12\%$ 时只值约 8929 元，就不值了。利率越高，越不划算为将来的收入现在付钱。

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

### Algorithms: a tool the student does not have

A student asked how fast merge sort is. The tutor wrote $T(n)=2T(n/2)+n$ and said that by the master theorem it is $\Theta(n\log n)$.

> **学生：** 主定理我们还没讲到。

The whole answer rested on the one tool the student named. The teacher takes the gap as their own and gets the same result from what the student does have, the recursion itself:

> **导师：** 抱歉，是我直接用了还没讲的东西。不用它也能算。先设 $n$ 是 2 的幂，把递归一层层展开：
>
> - 第 0 层是一个长度 $n$ 的问题，合并花 $n$；
> - 第 1 层是两个长度 $n/2$ 的，各花 $n/2$，合计还是 $n$；
> - 第 $k$ 层是 $2^k$ 个长度 $n/2^k$ 的，合计仍是 $n$。
>
> 分到长度为 1 为止，一共 $\log_2 n$ 层，每层 $n$，再加最底下 $n$ 个长度为 1 的问题。取 $T(1)=1$，$T(n)=n\log_2 n+n$，所以是 $\Theta(n\log n)$。比如 $n=8$：$T(2)=4$，$T(4)=12$，$T(8)=32=8\times3+8$。

### Molecular biology: the student says what they are picturing

The tutor had explained cloning a yeast gene by complementation: an $arg1$ mutant, which cannot make arginine, takes up plasmids from a library of yeast genome fragments and is plated without arginine.

> **学生：** 为什么最后长出来的那株就带 ARG1？

The tutor took it as a question about the library:

> **导师：** 文库是把酵母基因组切成很多段，分别装进质粒。每个细胞一般只拿到一个质粒，大多数拿到的是别的基因。没有精氨酸的培养基上，只有拿到 ARG1 那一段的细胞能长。
>
> **学生：** 这个我知道，可是它本来不就……
>
> **导师：** 本来不就什么？你接着说。
>
> **学生：** 它本来不就有 ARG1 吗？突变株只是这个基因坏了，所有细胞都带着它啊。

The first repair explained what the student already had. Finishing the sentence shows the picture: "has ARG1" as having the gene at all, and with that picture the question is fair. What was never said is which copy.

> **导师：** 对，染色体上那份坏的每个细胞都有。我说的“带 ARG1”是指质粒上那份好的。只有拿到好的那份，细胞才能自己合成精氨酸，所以长出来的都带着它。

### Chemistry: two pulls, taken one at a time

The tutor had explained in one paragraph why $\text{BH}_3$ is planar and $\text{NH}_3$ is pyramidal: bond angles, hybrid orbitals and the energy of the lone pair, all at once.

> **学生：** 氮那里我没跟上。孤对电子那部分和三个键那部分，各自想要怎样？混在一起了。

The content was right, and the student says which part. The second pass gives the frame first, then each side on its own line:

> **导师：** 先说总的：分子取能量最低的形状，这里有两边在拉。
>
> 1. 键这一边：三对成键电子互相排斥，在一个平面上互成 120° 时离得最远。这一边要平面。
> 2. 孤对这一边：氮还剩一对不成键的电子。2s 轨道能量比 2p 低，这对电子所在的轨道里，来自 2s 的部分越多，也就是 s 成分越多，就越稳定。平面时它只能待在纯 p 轨道里，弯成锥形才分得到一些 s 成分。这一边要锥形。
> 3. 硼没有孤对，只有第 1 条，所以 $\text{BH}_3$ 是平面。氮两条都有，折中成锥形，键角约 107°，比 120° 小。

### Finance: every step was clear, the point was not

The tutor derived the price of a share whose dividend grows at a constant rate forever, summing a geometric series to $P=D/(r-g)$, which needs $r>g$. Their example: next year's dividend 5 yuan, $r=8\%$, $g=3\%$, price 100 yuan.

> **学生：** 推导每一步都懂，级数收敛要 $r>g$。可这只是数学上的条件，还是有什么意思？

Another pass through the series would answer a question nobody asked. The teacher says what the condition means:

> **导师：** 有意思，而且很直接。第 $t$ 年的股利折回今天是 $D(1+g)^{t-1}/(1+r)^t$。$g\ge r$ 时这一项不会越来越小，加无穷多年，价格就是无穷大。没人会花无穷多的钱买一只股票，所以这个条件说的是：股利不可能永远以不低于 $r$ 的速度增长。
>
> **学生：** 可是有的公司这几年每年增长 20%，比 8% 高多了。
>
> **导师：** 几年可以，公式里的 $g$ 是永远。20% 要是一直持续下去，这家公司迟早比整个经济还大。所以这种公司分两段算：高增长的那几年逐年折现，之后接一个低于 $r$ 的长期增长率，再用这个公式。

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
