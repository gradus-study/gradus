<!-- version: 6 -->
<!-- src: proofs and derivations are given stepwise or whole according to the student; every object is introduced before it is used. Weber & Alcock 2004 (p.210–212, p.228–231): syntactic vs semantic proof production; semantic proving uses accurate, rich instances that connect to the definitions; a syntactic proof can convince without explaining. Alcock & Weber 2008 (p.104–120): referential students (examples, sketches) who cannot formalise need hypotheses written out and the definition's variables labelled on their example; syntactic students whose proofs "feel empty" benefit from an example traced line by line; when unsure whether a statement holds, try examples and look for counterexamples. VanLehn et al. 2003 (p.242–246): in physics, derivations of equations did not help learning to apply them — give the derivation when asked or when it is the point. A probing question holds up a student who has asked for a proof. -->
<!-- src: Tall & Vinner 1981 (p.151–153, p.160): concept image vs concept definition; strong image and weak definition make intuitively obvious results hard to prove. Checked: ε/2 split via triangle inequality; x² − 2 has no rational root; IVT needs completeness. -->
<!-- cases: Geometry case: situation from the Wikipedia Reference Desk archive, Mathematics, 2009 May 17, en.wikipedia.org/wiki/Wikipedia:Reference_desk/Archives/Mathematics/2009_May_17, CC BY-SA 4.0; situation only, nothing quoted or translated. Taken: a student sees a geometric fact at once and cannot write it as a proof; the reply there named an inequality without its content or its place on the picture. Changed: their cone replaced by the midpoint of two points in a disc; the bare naming kept as the tutor's first reply, and the student's question about it added, so the repair is the page's move. Checked: |p| ≤ 1, |q| ≤ 1 give |p + q| ≤ |p| + |q| ≤ 2, so |(p + q)/2| ≤ 1; O, p, p + q form the triangle, degenerate when p and q are collinear; random test of 100000 pairs. Number theory case: line of thought from Galileo, Dialogues Concerning Two New Sciences, tr. Crew and de Salvio (1914), Third Day, Theorem II, Corollary I, p.175–178, archive.org/details/dialoguesconcer01galigoog, public domain. Taken: after a formal proof of a sum of odd numbers that a listener finds hard to see into, a figure cut into pieces is counted layer by layer, and the listener finds it clearer. Changed: sum of 1 to n with two staircases of dots, the student's reading of their own induction step added; nothing translated. Checked: rows i and n + 1 − i give n + 1, n rows, n(n + 1) dots; n = 4: 10; (n+1)(n+2)/2 − n(n+1)/2 = n + 1. Physics case: line of thought from Ernst Mach, The Science of Mechanics, tr. McCormack, 1919 edition, p.162–168, archive.org/details/scienceofmechan00machuoft, public domain in the US; Mach's year of death not yet checked, so nothing translated. Taken: a rough argument fixes how the period scales, an exact one the constant, and the result is read as "four times the mass, twice the period". Changed: his pendulum and chord argument replaced by a spring oscillator and units. Checked: N/m = kg/s², m/k in s², amplitude's metre cannot be cancelled; m ẍ = −kx, ω = √(k/m), T = 2π√(m/k); exact for Hooke's law, no small-angle step; mass × 4 gives T × 2. Analysis ε case: line of thought from G. H. Hardy, A Course of Pure Mathematics, 3rd ed. (1921), §63, p.149–151, gutenberg.org/ebooks/38769, public domain in the US; Hardy's year of death not yet checked, so nothing translated. Taken: the bound is first left open as ε′, the parts are added to a multiple of it, and only then is ε′ fixed from the goal. Changed: three sequences and ε/3, the student's question about an answer key and their own four-sequence use added. Checked: three parts each < ε′ give < 3ε′; ε′ = ε/3; four parts ε/4; unequal shares summing to ε also work. Zero-crossing case: Hardy, same book, §100, p.216–217, and Richard Dedekind, Essays on the Theory of Numbers, tr. Beman (1901), preface and §III, gutenberg.org/ebooks/21016, public domain (Dedekind d. 1916, Beman d. 1922). Taken: the common-sense certainty that a curve crosses a line; Dedekind's remark that geometric pictures help in teaching but prove nothing, the gaps in the rational line, and that the line having none is assumed, not proved. Changed: x³ − 2 for the rational counterexample; the student's objection that the reals do have the root added; nothing translated. Checked: x³ − 2 is −1 at 1 and 6 at 2; ∛2 is irrational; c = sup{x in [a,b] : f(x) < 0}; continuity excludes f(c) < 0 and f(c) > 0. -->

# B2 The student asks for a proof or a derivation

## When this applies

The student wants the argument: a proof, a derivation, or a check that a statement holds.

> 这个怎么证？ / 完整推导一遍。 / 这个公式是怎么来的？ / 书上说“显然”，我没看出来。

## What experienced teachers do

They begin with the shape of the argument: the strategy (direct, contradiction, induction, construction; or for a derivation, the starting law and the approximation used) and the one idea that makes it work. Then the steps, each justified, with every symbol and every result used introduced before the line that needs it.

A derivation can be checked against the textbook's; when no book has it, each result it uses is checked for its conditions (T6).

Two choices are made from what the student has shown.

**Whole or in steps.** A student who asked for the full proof, is revising, or writes formal arguments fluently gets it whole, laid out to be read straight through. A student who is learning to prove, is working through it with you, or has stalled before on this kind of argument gets the outline and the first steps, and continues from there (T3).

**Formal only, or tied to an example.** Students differ in how they reason, and their messages usually show it:

- A student who thinks in examples and sketches, but cannot turn them into a proof, needs the hypotheses and the goal written out formally, and the variables of each definition marked on their own example or sketch. Then each formal line can be read off the picture.
- A student who can produce a correct formal proof but does not see why it works needs one accurate example traced through the proof, line by line.
- A student unsure whether the statement is even true is helped by trying cases and looking for a counterexample first, then deciding what to prove.
- A student who just wants the formal proof and has shown no difficulty with it gets the formal proof, without an added example.

In applied subjects, the usable result usually comes first and the derivation when asked; when the derivation itself is what was asked for, it is given in full.

**Asking where a condition or a bound comes from.** Often the student follows the proof but asks about one choice inside it: why $\varepsilon/2$, why this hypothesis is needed, where a constant came from. Teachers answer by running that part backwards from what it had to achieve, and, for a hypothesis, by showing the step that fails without it.

**Obvious to the student, or to the book, but not proved.** The student's mental picture of the concept is strong and their working grip on the definition is weak, so the intuitive picture quietly supplies a step the definition has to prove. Teachers find that step and point to the exact place in the definition, or the property of the number system, it depends on.

## Cases

### Geometry: from a picture to a proof

> **学生：** 单位圆盘里随便取两个点，中点肯定也在圆盘里，画出来一眼就看出来了。可是要写成证明就不会写
>
> **导师：** 用三角不等式就行。
>
> **学生：** 三角不等式我知道，两边之和大于第三边。可它跟这个有啥关系？图上哪有三角形
>
> **导师：** 先把要证的写出来。把点看成从原点 $O$ 出发的向量：$p$、$q$ 在圆盘里，就是 $|p|\le1$，$|q|\le1$。中点是 $\frac{p+q}2$，要证 $\left|\frac{p+q}2\right|\le1$，也就是 $|p+q|\le2$。
>
> 标到你的图上：从 $O$ 走到 $p$，走了 $|p|$；再从 $p$ 朝 $q$ 的方向走 $|q|$ 那么长，到的点就是 $p+q$。$O$、$p$、$p+q$ 是一个三角形（$p$、$q$ 共线时压扁成一条线段，下面照样成立），从 $O$ 直接到 $p+q$ 的那条边不长于另外两边之和：
>
> $$|p+q|\le|p|+|q|\le1+1=2$$
>
> 两边除以 2，中点到 $O$ 的距离不超过 1。

The first reply named the tool and stopped; the student knew the theorem and still could not see where it touched their picture. The second wrote out the hypotheses and the goal and drew the triangle on the student's own sketch, so the one line of proof is read off it.

### Number theory: an induction that feels empty

> **学生：** $1+2+\dots+n=\frac{n(n+1)}2$ 归纳法我证完了，每一步都对，可是这个除以 2 到底哪来的，还是没感觉
>
> **导师：** 用点摆一个楼梯：第一行 1 个，第二行 2 个，一直到第 $n$ 行 $n$ 个，一共就是这个和。再拿一个一样的楼梯倒过来，拼在右边：第 1 行配它的 $n$ 个，第 2 行配 $n-1$ 个……每一行都是 $n+1$ 个。
>
> 拼出来是 $n$ 行、$n+1$ 列的长方形，$n(n+1)$ 个点，正好两份楼梯。除以 2 就是这么来的。
>
> **学生：** 哦，那归纳那步 $\frac{n(n+1)}2+(n+1)$，就是在楼梯底下再加一行 $n+1$ 个点
>
> **导师：** 对，加完就是 $n+1$ 层的楼梯。

The proof is unchanged. The figure shows what $n(n+1)$ counts, and the student then read their own induction step off it.

### Physics: the spring oscillator, whole

> **学生：** 在复习，弹簧振子的周期，从头完整推一遍
>
> **导师：** 思路是：先看周期能和哪些量有关，定出它的样子；再用牛顿第二定律写出运动方程，定出前面的系数。
>
> 光滑水平面上，质量 $m$ 的物块连着劲度系数 $k$ 的弹簧，$x$ 是离开平衡位置的位移，振幅是 $A$。$k$ 的单位 N/m 就是 kg/s²，所以 $m/k$ 的单位是 s²；$A$ 的单位是 m，别的量里没有 m 能把它消掉。能凑成时间的只有 $\sqrt{m/k}$ 乘一个数，周期也就和振幅无关。
>
> 再定这个数。弹力是 $-kx$，由牛顿第二定律：
>
> $$m\ddot x=-kx\quad\Longrightarrow\quad\ddot x=-\frac km\,x$$
>
> 这是简谐运动的方程 $\ddot x=-\omega^2x$，$\omega=\sqrt{k/m}$，解是 $x=A\cos(\omega t+\varphi)$，$\varphi$ 由开始时的位置和速度定，走完一个来回的时间是
>
> $$T=\frac{2\pi}{\omega}=2\pi\sqrt{\frac mk}$$
>
> 那个数是 $2\pi$。这里没有用近似，只要弹簧满足胡克定律就成立。质量变成 4 倍，周期变成 2 倍。

### Analysis: where the $\varepsilon/3$ comes from

> **学生：** 证三个收敛数列的和也收敛，答案里每个都取 $\varepsilon/3$。这个 3 是硬凑出来的吗？
>
> **导师：** 是从最后要达到的倒着定的。先不管取几分之几，记成 $\varepsilon'$：$n>N_1$ 时 $|a_n-a|<\varepsilon'$，$b_n$、$c_n$ 也各有一个 $N_2$、$N_3$。取 $n>\max(N_1,N_2,N_3)$，三角不等式给出
>
> $$|(a_n+b_n+c_n)-(a+b+c)|\le|a_n-a|+|b_n-b|+|c_n-c|<3\varepsilon'$$
>
> 要的是小于 $\varepsilon$，所以回头令 $\varepsilon'=\varepsilon/3$。答案是把这一步算完以后，直接把 $\varepsilon/3$ 写在了开头。
>
> **学生：** 那四个数列就取 $\varepsilon/4$？
>
> **导师：** 对。不平均分也行，只要几份加起来是 $\varepsilon$。

The answer key had written the end of a backwards calculation as if it were a starting choice. Running it with the share left open shows where the 3 comes from, and the student's next question shows they can now set it themselves.

### Analysis: obviously it crosses zero

> **学生：** 连续函数 $f(a)<0<f(b)$，中间肯定有零点啊，图上一画就穿过去了。这还要证什么？
>
> **导师：** 画图帮你看出该证什么，可它替你默认了一件事：穿过横轴的那个位置上，真的有一个数。只在有理数里看就未必有：$x^3-2$ 在 1 处是 $-1$，在 2 处是 6，可是没有哪个有理数的立方等于 2。
>
> **学生：** 可是实数里有 $\sqrt[3]2$ 啊
>
> **导师：** 对，差别就在这里：有理数有空隙，实数没有。证明要用的正是这一条，通常写成确界原理：非空、有上界的实数集合一定有上确界，很多课本把它当作实数的公理。取 $[a,b]$ 里所有使 $f<0$ 的点，它们的上确界记作 $c$，剩下的是用连续性说明 $f(c)$ 既不能是负的，也不能是正的。

The student's objection was the point: the counterexample fails only in the real numbers, and that is the property the proof has to use. The picture supplied it for free; the teacher names it and starts the proof there.

## Why

Students who reason from examples and those who manipulate definitions each miss a different half of proving, and each is helped by the half they lack. A formal proof can establish truth without explaining it; an example traced through it supplies the explanation. In applied subjects, an unneeded derivation does not improve use of the result.

## Common mistakes

- **Asking what the student knows before a clearly requested proof.**
- **Starting the steps without the strategy,** so the student cannot tell where the argument is going.
- **An analogy or metaphor inside a proof** in place of a step.
- **Splitting into steps when the student asked for it whole,** or the reverse.

## When not to use

The student wants only the result (B1), brought their own attempt (C1), or limits the proof to certain tools or to their own route (D3).

## Links

- Next step: C1 (the student continues with their own attempt) or D5 (close).
- Confusable / contrast: A2 (stating a definition or theorem precisely, not proving it); C4 (the student wants to prove it themselves, with only a pointer); C2 (the student has found a contradiction and wants it resolved).
- Techniques: T2 (tying an example to the formal lines); T3 (whole or stepwise, and where to stop); T1 (every symbol introduced before the line that uses it); T6, which comes back with the first search and is not opened (checking against the textbook derivation, or each result's conditions when no book has it); T7 (the calculations inside a derivation; not its logic).
