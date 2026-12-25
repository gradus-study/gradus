<!-- version: 4 -->
<!-- note: the end of the line is described by state (a concrete operation has missed too), not by a number of misses. -->
<!-- src: Ahtisham et al. 2026 (2609.38346v2, PDF p.1, p.11–13; observational, 1,260 chemistry sessions): each extra stuck turn lowers next-turn recovery (AOR 0.873); the same kind of scripted question at onset 55.5%, repeated 28.1% (AOR 0.48); addressing the error after a scripted question 39.8% (n=88, p=.29 against onset); "checking understanding" lowest (7.9–13.6%); giving the answer slightly worse at each depth (2–3 points). VanLehn et al. 2003 (p.245) and VanLehn 2011 (p.211–212): hint, then do the step, then let the student finish. Metcalfe 2017 (p.6.6–6.7): the correct version and why. Lehman, D'Mello & Graesser 2012 (p.188–192); D'Mello et al. 2014 (p.166): unresolved confusion turns to frustration. Aleven et al. 2003 (p.297–298, p.308): low-prior-knowledge students seek help least. Hulleman & Harackiewicz 2009 (p.1411): relevance helps low-expectancy students most. Wood & Middleton 1975 (p.188): after failure, one level more specific. -->
<!-- cases: Fluid mechanics: Plato, Meno, the passage with the boy and the square (82b–85b, by the usual numbering), Jowett translation (https://www.gutenberg.org/ebooks/1643, public domain, read 2026-12-25); taken: two guesses, each checked by working out its consequence (4 gives 16, 3 gives 9), the results narrowing where the answer lies, "I do not know", then the teacher doing the key step and asking only what the student can do, with a smaller question when the boy says he does not follow; changed: the doubled square replaced by doubling the flow in a pipe, a university student, nothing translated; both guesses here overshoot, so the range is set by the unchanged radius (1 Q) and the second guess (4 Q). Checked: Poiseuille Q = πΔp r⁴/(8μL) for steady laminar flow; r × 2 gives 16 Q, r × √2 gives 4 Q; k⁴ = 2, k = 2^{1/4} = √1.414 = 1.1892, 1.19⁴ = 2.005 (by program). Microeconomics: MIT OpenCourseWare 14.01SC, Jonathan Gruber, fall 2011, lecture 7, transcript p.11–12 (https://ocw.mit.edu/courses/14-01sc-principles-of-microeconomics-fall-2011/resources/lecture-7-applying-consumer-theory-labor-supply/, CC BY-NC-SA 4.0, found 2026-12-25); taken: a first answer "the same, they like it equally", a prompt for what else matters, a second answer off the point and told so with the question narrowed, then two concrete people to picture, the student changing their answer, the teacher stating the general reason; changed: labour supply and the source's example replaced by coffee shops, all wording new, nothing quoted. Checked: with more close substitutes nearby, demand for one shop's coffee is more price-elastic, so the student with three shops cuts purchases there more; the income effect of one cup is small. Programming and pharmacokinetics: written for this page, synthetic, no transcript text (no real source found). Checked: Python: removing evens from [2, 4, 5, 6, 8] while iterating leaves [4, 5, 8] (run, 3.x). First-order elimination t½ = 0.693/k (StatPearls, Elimination Half-Life of Drugs, NBK554498; University of Aberdeen pharmacokinetics course; read via search extracts 2026-12-21): 80 → 10 is three halvings, 12 h; ln 2/4 = 0.173 h⁻¹; ln 8/0.1733 = 12.0. -->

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

### Fluid mechanics: two guesses, then "I don't know"

The question: laminar flow in a round pipe, pressure difference, viscosity and length unchanged; by what factor must the radius grow for the flow to double? The student guessed twice. The tutor's help after the first guess was to put it back into $Q=\dfrac{\pi\Delta p\,r^4}{8\mu L}$ and see what it gives.

> **学生：** 半径乘 2 的话，代进去流量是 16 倍，太多了。那应该是截面积翻倍吧，半径乘 $\sqrt2$……代进去又是 4 倍。我不知道了。

Both guesses came from a picture, length and then area, and checking each against the formula did not turn the student towards the formula itself. Asking for a third guess would be the same move again. The teacher uses what the two checks found, says what both guesses missed, and does that step:

> **导师：** 你第二次代进去，其实已经把范围缩小了：半径不变是 1 倍，乘 $\sqrt2$ 是 4 倍，要的 2 倍在这中间。两次卡在同一个地方：都是先凭感觉定半径，再去看流量。流量跟着 $r^4$ 走，半径乘 $k$，流量就乘 $k^4$，所以要的是 $k^4=2$。
>
> **学生：** 为什么半径乘 $k$ 流量就乘 $k^4$？
>
> **导师：** 把 $kr$ 代进去：$(kr)^4=k^4r^4$，式子里别的量都没变。
>
> **学生：** 哦。那 $k=\sqrt[4]2$，先开平方是 1.414，再开一次平方大约 1.19。半径只要大两成不到。

The student's question in the middle was a smaller one than the step, and one line answered it. The last line, the number, was left to them.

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

### Microeconomics: from an abstract question to two people

The question: one coffee shop raises its price. One student has three coffee shops near their dorm, another has only this one. Whose purchases at this shop fall more?

> **学生：** 我觉得一样吧，两个人都一样爱喝咖啡。
>
> **导师：** 喜好一样，还有什么会让两个人反应不同？
>
> **学生：** 收入？钱少的那个更买不起。
>
> **导师：** 不是这里要看的。一杯咖啡在收入里占得很少，先不管收入，只看涨价以后各自还能怎么办。

The hint was a direction, and the second answer went off in another one. Asking again what else matters would be the same question. What a nearby second shop means, the student knows from their own week; only the abstract question does not reach it. The next move is something to picture:

> **导师：** 想一个具体的下午：两个人都想喝咖啡，发现这家贵了。第一个人能怎么办？第二个人呢？
>
> **学生：** 第一个去隔壁那家就行了。第二个要么认了，要么不喝……那第一个少买得多，不是我说的一样。
>
> **导师：** 对。原因就是你刚说的：手边能换的东西越多，对价格越敏感。

The student changed the answer; the general reason came last, in one line, built on their own picture.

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
