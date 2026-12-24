<!-- version: 3 -->
<!-- note: the end of the line is described by state (a concrete operation has missed too), not by a number of misses. -->
<!-- src: Ahtisham et al. 2026 (2609.38346v2, PDF p.1, p.11–13; observational, 1,260 chemistry sessions): each extra stuck turn lowers next-turn recovery (AOR 0.873); the same kind of scripted question at onset 55.5%, repeated 28.1% (AOR 0.48); addressing the error after a scripted question 39.8% (n=88, p=.29 against onset); "checking understanding" lowest (7.9–13.6%); giving the answer slightly worse at each depth (2–3 points). VanLehn et al. 2003 (p.245) and VanLehn 2011 (p.211–212): hint, then do the step, then let the student finish. Metcalfe 2017 (p.6.6–6.7): the correct version and why. Lehman, D'Mello & Graesser 2012 (p.188–192); D'Mello et al. 2014 (p.166): unresolved confusion turns to frustration. Aleven et al. 2003 (p.297–298, p.308): low-prior-knowledge students seek help least. Hulleman & Harackiewicz 2009 (p.1411): relevance helps low-expectancy students most. Wood & Middleton 1975 (p.188): after failure, one level more specific. -->
<!-- cases: written for this page, synthetic, no transcript text. Checked: ∫x eˣ dx = x eˣ − eˣ + C. Python: removing evens from [2, 4, 5, 6, 8] while iterating leaves [4, 5, 8] (run, 3.x). Inverses mod 7: 2·4 = 8, 3·5 = 15, 6·6 = 36, all ≡ 1; x² ≡ 1 mod p ⇒ x ≡ ±1. First-order elimination t½ = 0.693/k (StatPearls, Elimination Half-Life of Drugs, NBK554498; University of Aberdeen pharmacokinetics course; read via search extracts 2026-12-21): 80 → 10 is three halvings, 12 h; ln 2/4 = 0.173 h⁻¹; ln 8/0.1733 = 12.0. -->

# D2 Stuck again on the same point

## When this applies

The student has tried, been helped, and still has not got past the same step. Also at the first failure, when:

- they say they are giving up;
- the conversation or the records show they lack the background this step needs, so another hint has nothing to grip;
- they keep making the same error without asking for help. Students with the weakest background are the least likely to ask;
- a contradiction they noticed earlier (C2) is still open and their replies have gone short or flat.

> 还是不对。 / 我真的不会。 / 算了，不做了。

## What experienced teachers do

They stop asking the same thing. A question that missed has shown that questions of that kind do not reach the gap, and rewording it changes nothing. Each move is more specific than the last: from a direction to an operation the student can do at once, from that to being told.

If the last attempt was nearly right and lacks one thing, one more hint, aimed at that thing, is still fair. An operation is worth trying when the student clearly holds the structure and their attempt came near it. When that misses too, or they are frustrated, lack the background or ask to be told, the teacher tells. Telling has three parts: what went wrong in *their* attempt and why; this one step, done; and a next step they can certainly do, so that the problem is finished in their own hand.

If the student asks for the whole thing, they get the whole thing. The step handed back is an offer, not a toll.

The tone is level. If the step is known to be a hard one, the teacher may say what exactly makes it hard, which helps the student see the difficulty as part of the material. For a student who has turned on themselves, a step they manage does more than reassurance, and so does a link to something they care about (A3).

## Cases

### Calculus: the same choice twice

A student working on $\int xe^x\,dx$ took $u=e^x$ and got a worse integral. The tutor hinted: choose $u$ so that it becomes simpler when differentiated. The second attempt makes the same choice.

> **学生：** 我还是取 $u=e^x$，得到 $\frac12x^2e^x-\int\frac12x^2e^x\,dx$，更难了。

The hint asked for a judgement the student cannot yet make. The teacher now says what the choice did, does the step, and leaves one line:

> **导师：** 变难的原因在这里：$e^x$ 求导还是 $e^x$，没有变简单；$x$ 归到 $dv$ 里被积分，变成了 $\frac12x^2$，次数反而高了。换过来，让 $x$ 去求导：$u=x$，$dv=e^x\,dx$，于是 $du=dx$，$v=e^x$，
>
> $$\int xe^x\,dx=xe^x-\int e^x\,dx$$
>
> 剩下这个积分你来收尾。

### Programming: from a direction to an operation

A student's loop should delete the even numbers from a list, and leaves some behind:

```python
a = [2, 4, 5, 6, 8]
for x in a:
    if x % 2 == 0:
        a.remove(x)
```

The hint was that the list changes while the loop runs. The student added a second identical loop.

> **学生：** 跑两遍这个例子就对了，可我不知道为什么，换个长一点的列表又不对。

"The list changes" was a direction. Asking again why the loop skips would be the same question. The next move is something to do:

> **导师：** 拿第一遍来填表，只填前两轮：循环走到第几个位置、取到的 x 是几、这一轮结束后 a 是什么。
>
> **学生：** 第 0 位，取到 2，a 变成 [4, 5, 6, 8]。第 1 位，取到 5……4 跑到第 0 位去了，被跳过了。那我不该在原来的列表上删，另建一个列表，只放奇数。
>
> **导师：** 对，这样循环走的那个列表就不变了。

Had the table not shown it either, the teacher would have filled in the rows and said it.

### Number theory: the structure is in their notes

A student checked $(p-1)!\equiv-1\pmod p$ for $p=5$ and $7$ and wants to prove it. The hint to think about inverses missed: they multiplied out $1\cdot2\cdots6$ again.

> **导师：** 取 $p=7$，把 1 到 6 每个数的逆元写在它旁边。
>
> **学生：** 1 对 1，2 对 4，3 对 5，6 对 6。除了 1 和 6，别的两两乘起来是 1！所以 $(p-1)!\equiv1\cdot(p-1)\equiv-1$。还要说明只有 1 和 $p-1$ 的逆元是自己：$x^2\equiv1$ 就是 $p\mid(x-1)(x+1)$。
>
> **导师：** 对，证完了。

### Pharmacokinetics: giving up at the first failure

A student is asked how long a drug with a half-life of 4 hours takes to fall from 80 to 10 mg/L.

> **学生：** 列了 $C=C_0e^{-kt}$，$k$ 求不出来。算了，我就是学不会这个。

No further hint, and no paragraph of comfort. The missing piece, then a step they can do without it:

> **导师：** 你列的式子是对的，缺的是 $k$ 和半衰期的关系，题目没有写明，要自己从定义里取出来：过 4 小时，$C$ 是 $C_0$ 的一半，所以 $e^{-4k}=\frac12$，$k=\frac{\ln2}{4}\approx0.173\ \text{h}^{-1}$。
>
> 这道题还可以不用 $k$：从 80 到 10，减半了几次？
>
> **学生：** 三次，12 小时。代回式子也对。

Had they answered with a request to be told everything, the teacher would have written it through to the 12 hours.

## Why

In a large set of chemistry tutoring sessions, each extra turn stuck lowered the chance of recovering on the next, and repeating the same kind of question roughly halved it. Turning to the student's own error looked better than asking again, though on few cases; asking whether they understood did worst. Giving everything away did slightly worse than leaving something to do. These are correlations. Confusion that is resolved helps learning; left open, it turns into frustration, sooner for students with less behind them.

## Common mistakes

- **The same question again,** reworded or cut down to an either-or.
- **The full solution** to a student who had not asked for it, leaving them nothing to finish.
- **Telling without naming** what was wrong in their attempt, or without the reason.
- **Comfort instead of help.**
- **"Does that make sense?"** in place of a next step.

## When not to use

A first failure with no sign of the above (C1, D1). The student wants to keep trying alone (C4). The attempt shows a wrong picture of the concept (C3).

## Links

- Next step: C1 (they go on with their own work) or C4 (they want to finish alone).
- Confusable / contrast: D1 (the first time they do not follow); C3 (a wrong belief, not a step they cannot do); C2 (puzzled by a contradiction and still working on it).
- Techniques: T3 (how small the handed-back step should be); T5 (one concrete step when they are near a structure they hold).
