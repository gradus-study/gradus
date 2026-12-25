<!-- version: 3 -->
<!-- src: Fyfe et al. 2014 (print p.9, 12–17, 21): concrete and abstract help when treated as referring to each other, so the correspondence must be stated; fluent students may go straight to symbols. Goldstone & Son 2005: concrete aids the current problem, idealised aids transfer. Weber & Alcock 2004 (p.228–230) and Alcock & Weber 2008 (p.111, p.117–120): useful instances are rich, accurate and connectable to the definition; label the definition's variables on the example. Tennyson & Park 1980: all critical attributes plus a near-miss non-example. Tall & Vinner 1981 (p.153): a correct definition can sit unused beside a different concept image — instances test the image. -->
<!-- cases: Sequence case: line of thought from G. H. Hardy, A Course of Pure Mathematics, 3rd ed. (1921), §58–59 and §62, p.138–145, gutenberg.org/ebooks/38769, public domain in the US; Hardy's year of death not yet checked, so nothing translated. Taken: the reader's "gets closer and closer" is stated first and shown to be loose, then the definition, then ε and N found on one sequence, then sequences that oscillate shown not to converge. Changed: n/(n+1) and the point 1.5 that it also gets closer to, the student's near miss (−1)^n + 1/n; wording new. Checked: |n/(n+1) − 1| = 1/(n+1) < 0.01 from n = 100, so N = 99; N ≥ 1/ε − 1 in general; 1.5 − n/(n+1) > 0.5 for every n; odd terms of (−1)^n + 1/n are 0, −2/3, −4/5, …, at distance ≥ 1 from 1; consecutive terms differ by at least 1.5 (minimum at n = 1). Probability case: situation and moves from MIT OpenCourseWare 6.041 (Fall 2010), lecture 3, ocw.mit.edu/courses/6-041-probabilistic-systems-analysis-and-applied-probability-fall-2010/, CC BY-NC-SA 4.0 (taken from an earlier summary of that lecture; the lecture itself not reread). Taken: a student does not accept that disjoint events are far from independent; the definition computed first, then, when the student still objects, the conditional probability falling to 0. Changed: events, numbers and wording new; the independent pair beside it added. Checked: P(heart) = P(spade) = 1/4, product 1/16, intersection 0; P(spade | heart) = 0; P(heart and king) = 1/52 = 1/4 × 1/13, P(king | heart) = 1/13. Philosophy case: line of thought from Plato, Theaetetus, tr. Jowett, 201a–c, gutenberg.org/ebooks/1726, public domain in the US; Jowett's year of death not yet checked, so nothing translated. Taken: knowledge proposed as true belief; a case of true belief without grounds (his jurors persuaded without having seen) shows it is not enough; the speaker then adds an account, and whether that suffices is left for later. Changed: the jurors replaced by a guessed multiple-choice answer; the student adds the condition themselves; the later counterexamples to justified true belief mentioned without names. Checked: a lucky guess is the standard example of true belief that is not knowledge; counterexamples to justified true belief are standard in epistemology. -->

# T2 Example and formal statement

Technique page. Situation pages link here: A1 (a case before the statement), A2 (an instance after the definition), B2 (an example traced through a proof), B3 (an instance as intuition), C1, D1. Which comes first, the instance or the statement, depends on the student and the situation; this page is about making the two refer to each other.

## Choosing the instance

The choice of instance does most of the teaching. Good teachers check three things:

- **It yields the pattern.** Working it makes the general behaviour visible; a case where nothing interesting happens shows nothing.
- **It is accurate.** It has no features the general object lacks; an instance with an extra property invites the student to think every instance has it. If an instance has such a feature, a second one without it goes beside it.
- **It connects back.** Each part of it can be pointed to in the formal statement.

The instance uses objects the student knows, in their notation and units. One is usually enough; a second that differs in one respect helps when the point is what changes between them.

## Tying them together

Whichever came first, the teacher states the correspondence instead of leaving it implicit: in the buffer case on A1, that the 0.18 and 0.22 mol the student computed are the ammonia and the ammonium in the formula. When a definition has variables, the teacher marks them on the example or sketch: this is $\varepsilon$, this is $N$, this is the point $x$. Students who reason well from examples but cannot write proofs usually lack exactly this link; students who can write the definition but use a different picture of the concept need an instance that tests the picture.

**All the conditions, then a near miss.** The definition lists every condition, and one case that satisfies all but one of them and fails shows what each condition excludes.

## Cases

### Analysis: the limit of a sequence

> **学生：** $\frac n{n+1}$ 越来越接近 1，这我懂。可是“收敛”真正的定义是什么？
>
> **导师：** 先看“越来越接近”哪里不够：$\frac n{n+1}$ 也越来越接近 1.5，每一项都比前一项离 1.5 近一点，可它不会趋于 1.5，离 1.5 始终差 0.5 以上。要说的是差距能小到任意小。
>
> 定义是：$a_n\to L$，就是对任意 $\varepsilon>0$，都有一个 $N$，使得只要 $n>N$，就有 $|a_n-L|<\varepsilon$。
>
> 对到你的数列上：$a_n=\frac n{n+1}$，$L=1$，差距是 $|a_n-1|=\frac1{n+1}$。$\varepsilon$ 是允许差多少，比如 0.01；$N$ 是从哪一项以后都合格，这里 $N=99$，因为从第 100 项起 $\frac1{n+1}$ 都小于 0.01。换成别的 $\varepsilon$，取 $N\ge\frac1\varepsilon-1$ 就行。对 1.5，取 $\varepsilon=0.5$ 就找不到 $N$。
>
> **学生：** 那 $(-1)^n+\frac1n$ 呢？偶数项也越来越接近 1 啊
>
> **导师：** 偶数项是，奇数项在 $-1$ 附近。取 $\varepsilon=0.5$，奇数项离 1 都不小于 1，再往后也没有一项合格，找不到 $N$，所以不收敛到 1。换别的 $L$ 也不行：相邻两项至少差 1.5，不可能都离 $L$ 不到 0.5。

The tutor began by showing what was loose in the student's own phrase, with the student's own sequence, and then gave the definition. Each letter of it points at something on that sequence. The near miss came from the student, and it fails at one place that can be named.

### Probability: the near miss that defines

> **学生：** 两个事件独立，就是它们没有交集吧？比如抽一张牌，抽到红桃和抽到黑桃。
>
> **导师：** 不是，这两个事件恰恰不独立。$A$、$B$ 独立的定义是
>
> $$P(A\cap B)=P(A)\,P(B)$$
>
> 在你的例子里，$A$ 是红桃，$B$ 是黑桃，一张牌不可能两样都是，左边是 0；右边是 $\frac14\times\frac14=\frac1{16}$，不相等。
>
> **学生：** 可它俩互不影响啊，抽到红桃又不会让黑桃怎么样
>
> **导师：** 换个问法看：知道抽到的是红桃，它是黑桃的概率是多少？
>
> **学生：** 0……哦，本来是 $\frac14$
>
> **导师：** 对，知道一个，另一个的概率从 $\frac14$ 变成了 0，影响大得很。对照一下红桃和 K：一张牌既是红桃又是 K 的概率是 $\frac1{52}$，正好等于 $\frac14\times\frac1{13}$。知道是红桃，它是 K 的概率还是 $\frac1{13}$，这两个才独立。

The definition alone did not move the student, who still had the everyday sense of "互不影响". The conditional question let them see the influence themselves, and a pair that does satisfy the definition stands beside the one that does not.

### Philosophy: a true belief that is not knowledge

> **学生：** 知识不就是真的信念吗？我信了，而且信的是对的
>
> **导师：** 拿一个例子逐条对。选择题第 5 题你完全不会，凭感觉选了 C，还挺有把握，就信它是 C，结果真是 C。
>
> - 是真的：答案就是 C。
> - 你相信它：对。
>
> 两条都满足，可我们不会说你知道第 5 题的答案，你是蒙对的。
>
> **学生：** 那再加一条，得有理由
>
> **导师：** 这一条排除的正是蒙对：蒙的时候你什么理由都没有。加上以后，定义变成“有理由的真信念”。它够不够，是下一个问题，后来也有人找到了三条都满足却仍然不算知道的例子。

The case satisfies every condition the student stated and still fails, so the student sees what the missing condition is for, and supplies it themselves.

## Why

Students benefit from concrete and abstract forms only when they treat them as two descriptions of the same thing, so the correspondence has to be said. People who reason well from instances use ones that are rich, accurate and tied to the definitions; instances that carry extra properties teach those properties too. Definitions are learned more precisely with a non-example that differs in one condition.

## Common mistakes

- **An instance chosen for familiarity, not for what it shows.**
- **An instance with extra properties,** left uncorrected.
- **Variables left unanchored:** $\varepsilon$, $N$ or $\tau$ appear without being shown on the example.
- **The case and the statement in separate paragraphs** with no sentence linking them.
- **Several instances at once** before the student has taken in one.

## Links

- Used from: A1, A2, B2, B3, C1, D1.
- See also: T1 (introducing each symbol); T4 (a second system with the same relation is a comparison, not an instance of the same thing).
