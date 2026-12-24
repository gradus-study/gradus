<!-- version: 2 -->
<!-- src: Fyfe et al. 2014 (print p.9, 12–17, 21): concrete and abstract help when treated as referring to each other, so the correspondence must be stated; fluent students may go straight to symbols. Goldstone & Son 2005: concrete aids the current problem, idealised aids transfer. Weber & Alcock 2004 (p.228–230) and Alcock & Weber 2008 (p.111, p.117–120): useful instances are rich, accurate and connectable to the definition; label the definition's variables on the example. Tennyson & Park 1980: all critical attributes plus a near-miss non-example. Tall & Vinner 1981 (p.153): a correct definition can sit unused beside a different concept image — instances test the image. -->
<!-- cases: written for this page. Checked: a_n = 1/n, ε = 0.1 → N = 10; N = ⌈1/ε⌉; (−1)^n does not converge to 0 and, jumping by 2, to no L; disjoint events with positive probability are dependent (die: P(A∩B)=0 ≠ 1/36). Stopped clock: Russell, Human Knowledge (1948), used against knowledge as justified true belief; Gettier 1963. -->

# T2 Example and formal statement

Technique page. Situation pages link here: A1 (a case before the statement), A2 (an instance after the definition), B2 (an example traced through a proof), B3 (an instance as intuition), C1, D1. Which comes first, the instance or the statement, depends on the student and the situation; this page is about making the two refer to each other.

## Choosing the instance

The choice of instance does most of the teaching. Good teachers check three things:

- **It yields the pattern.** Working it makes the general behaviour visible; a case where nothing interesting happens shows nothing.
- **It is accurate.** It has no features the general object lacks; an instance with an extra property invites the student to think every instance has it. If an instance has such a feature, a second one without it goes beside it.
- **It connects back.** Each part of it can be pointed to in the formal statement.

The instance uses objects the student knows, in their notation and units. One is usually enough; a second that differs in one respect helps when the point is what changes between them.

## Tying them together

Whichever came first, the teacher states the correspondence instead of leaving it implicit: in the buffer case on A1, that the 0.09 and 0.11 mol the student computed are the acetate and the acetic acid in the formula. When a definition has variables, the teacher marks them on the example or sketch: this is $\varepsilon$, this is $N$, this is the point $x$. Students who reason well from examples but cannot write proofs usually lack exactly this link; students who can write the definition but use a different picture of the concept need an instance that tests the picture.

**All the conditions, then a near miss.** The definition lists every condition, and one case that satisfies all but one of them and fails shows what each condition excludes.

## Cases

### Analysis: the limit of a sequence

> **学生：** $\frac1n$ 越来越接近 0，这我懂。可是“收敛”真正的定义是什么？
>
> **导师：** $a_n\to L$ 是说：对任意 $\varepsilon>0$，都有一个 $N$，使得只要 $n>N$，就有 $|a_n-L|<\varepsilon$。
>
> 对到你的数列上：$a_n=\frac1n$，$L=0$。$\varepsilon$ 是允许差多少，比如 0.1；$N$ 是从哪一项以后都合格，这里 $N=10$，因为第 11 项起 $\frac1n$ 都小于 0.1。换成别的 $\varepsilon$，取一个不小于 $\frac1\varepsilon$ 的 $N$ 就行。“越来越接近”就成了“不管允许差多少，从某一项起全都合格”。
>
> **学生：** 那 $(-1)^n$ 呢？它离 0 也一直不远。
>
> **导师：** 它不收敛到 0：取 $\varepsilon=0.5$，每一项离 0 都是 1，没有一项合格。换别的 $L$ 也不行，相邻两项相差 2，不可能都离 $L$ 不到 0.5。

Each letter of the definition points at something on the student's own sequence. The near miss came from the student, and it fails at one place that can be named.

### Probability: the near miss that defines

> **学生：** 两个事件独立，就是它们没有交集吧？比如掷一次骰子，掷出 1 和掷出 2。
>
> **导师：** 不是，这两个事件恰恰不独立。$A$、$B$ 独立的定义是
>
> $$P(A\cap B)=P(A)\,P(B)$$
>
> 在你的例子里，$A$ 是掷出 1，$B$ 是掷出 2，不可能同时发生，左边是 0；右边是 $\frac16\times\frac16=\frac1{36}$，不相等。从意思上看也是这样：知道掷出了 1，就知道一定没有掷出 2，一个事件的结果告诉了你另一个的结果。

### Philosophy: every condition met, and still not enough

> **学生：** “知识就是有理由的真信念”，这个定义还有哪里不够？我觉得挺完整的。
>
> **导师：** 拿一个例子逐条对。你抬头看走廊里的钟，指着三点，就相信现在是三点。现在确实是三点，可是这只钟在昨天三点就停了。
>
> - 是真的：现在就是三点。
> - 你相信它：对。
> - 你有理由：这只钟一向很准，你也看不出它停了。
>
> 三条都满足，我们却不会说你知道现在是三点，因为你只是碰巧看对了。所以光有这三条不够，“碰巧对了”的情形没有被排除。

The case is marked against each condition in turn, so the student sees that the definition lets it through.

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
