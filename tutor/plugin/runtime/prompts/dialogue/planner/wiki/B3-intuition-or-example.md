<!-- version: 5 -->
<!-- Situation page; read-only for the planner; returned by open_page("B3"). -->
<!-- why there is no fixed order: whether the definition or the example comes first depends on the student (A1, T2). The conditions on an everyday comparison (a real single object, relations not looks) are on T8, which must be open before one is planned; this page keeps the test, an explanation the student can use. -->
<!-- why "intuition" is not taken to mean a metaphor: students differ in whether an everyday comparison helps them. Many who ask for intuition want one inside the subject, or a more general example built on the original problem. -->
<!-- src: Weber & Alcock 2004 (p.228–230) and Alcock & Weber 2008: good instances are rich enough to infer from, accurate, and connect to the formal definition. Podolefsky & Finkelstein 2006: the representation chosen decides which features students carry over, including wrong ones. Fyfe et al. 2014: concrete helps when the link to the abstract is explicit. -->
<!-- cases: Entropy case: situation from the Wikipedia Reference Desk archive, Science, 2012 December 9, "entropy in information science and thermodynamics", en.wikipedia.org/wiki/Wikipedia:Reference_desk/Archives/Science/2012_December_9, CC BY-SA 4.0; situation only, nothing quoted or translated. Taken: the asker knows entropy from file compression, not from thermodynamics; the two formulas set side by side do not help and the asker says so; a plain statement of what is being counted does; the asker then makes the example from their own field, molecules all on one side like a file of one repeated bit. Changed: wording new, the formula round shortened to one, the counting table and the bit count added. Checked: C(6,k) = 1, 6, 15, 20, 15, 6, 1, total 64; for W equally likely states H = log₂W bits and S = k ln W, so S = (k ln 2) H; log₂20 = 4.32. Eigenvector case: situation and moves from MIT OpenCourseWare 18.06 (Spring 2010), lecture 21, ocw.mit.edu/courses/18-06-linear-algebra-spring-2010/, CC BY-NC-SA 4.0. Taken: most vectors change direction and a few do not; several vectors tried, including one that is not an eigenvector; the student made to find one themselves, including one that turns round. Changed: matrices, vectors and wording new; the student's reading of a reversed vector as "not counting" added. Checked: [[1,2],[2,1]] takes (1,0) to (1,2), (1,1) to (3,3), (1,−1) to (−1,1). Ventricle case: situation from the Reference Desk archive, Science, 2017 February 1, "Human Respiratory system", CC BY-SA 4.0, situation only; and T. H. Huxley, Lessons in Elementary Physiology (1885), lesson II §8–9, p.36, archive.org/details/lessonsinelement1885huxl, public domain in the US, Huxley's year of death not yet checked, so nothing translated. Taken: the answer that worked gave the two systolic pressures and said that hearts working against higher pressure grow thicker walls; Huxley: the left ventricle does more work. Changed: wording new; the ranges follow the reply there; the student's hypertension question added. Checked: systolic pressure about 100–140 mmHg in the left ventricle, 15–30 mmHg in the right; ratio about five; chronic pressure overload thickens the wall: systemic hypertension the left ventricle, pulmonary hypertension the right. Law case: line of thought from The Institutes of Justinian, tr. Moyle, book III, title 27, §6, gutenberg.org/ebooks/5983, public domain (Moyle d. 1930). Taken: money paid by mistake when not owed must be returned, and this is not a contract, since the payer meant to discharge a debt, not make one. Changed: a rent paid twice; the four elements marked one by one, and the student's question about a knowing payment, added; nothing translated. Checked: Civil Code of the PRC arts. 122 and 985; four elements as in standard teaching (gain, loss, causal link, no legal ground); art. 985(3): no return for a payment made knowing there was no duty to pay. -->

# B3 The student wants intuition or an example

## When this applies

> 直观上怎么理解？ / 能举个例子吗？ / 式子我会推，就是看不出它在说什么。

The student has, or has been given, a formal statement and wants to see what it is about.

## What experienced teachers do

Usually the best intuition is a well-chosen instance of the thing itself, not a picture of something else. Students who ask for intuition in a technical subject mostly want to see the concept act on a concrete object, often the very problem they are working on, not to be told what it resembles.

Good teachers choose that instance with care:

- **It shows the idea at work,** so the student can see what the formal statement is saying happen.
- **It is accurate,** with no properties the general concept lacks.
- **It is tied back to the statement:** after the instance, the teacher says which part of the formula or definition each feature of the instance corresponds to.

What counts as intuition differs between students. A mathematically trained student asking for intuition usually means intuition *inside* the mathematics: a figure, a geometric reading, a special case, something that translates straight back into the formulas; such students often reject everyday comparisons outright. A student meeting the subject from scratch may find one real, familiar everyday source helpful. The conversation and About-me usually show which.

Other forms of intuition that work: a figure or a small table of values; another representation the student already knows (T4); a limiting or extreme case where the behaviour becomes obvious; the reason in words, one causal link at a time.

An everyday comparison is occasionally the clearest route, when it leaves the student with an explanation they can use. Open T8 before one goes into the plan: it says what counts, what source to take, where it goes and how it is written. In medicine, comparisons are limited to form and position; mechanisms are explained directly.

## Cases

### Thermodynamics: the entropy they already know

> **学生：** 信息论的熵我懂，就是压缩文件那个。热力学的熵 $S=k\ln W$ 跟它是一回事吗？
>
> **导师：** 写法几乎一样：信息熵在所有情况等可能时是 $H=\log_2W$，热力学熵是 $S=k\ln W$，只差一个常数，$S=(k\ln2)\,H$。
>
> **学生：** 这个我看书也看到了，就是把两个公式摆一起。我是不知道 $W$ 在热力学里到底数的是啥
>
> **导师：** 那不看公式，说它数什么。你只知道一个粗的描述，比如“左边几个分子”，$W$ 是符合这个描述的具体排法有几种。6 个分子，盒子分左右两半：
>
> | 左边几个 | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
> |---|---|---|---|---|---|---|---|
> | 排法 | 1 | 6 | 15 | 20 | 15 | 6 | 1 |
>
> 熵大，就是知道了粗的描述以后，还差很多信息才能说清是哪一种。
>
> **学生：** 哦，那全在左边就像一个全是 0 的文件，一句话就说完了。左右各一半有 20 种，要说清是哪种还得再给 4 位多
>
> **导师：** 对，$\log_2 20\approx4.3$ 位。全在左边是 0 位。

Putting the two formulas side by side did nothing for this student; they had seen it already. What worked was saying in words what $W$ counts, and the student then made the example in their own field. The tutor only checked the number.

### Linear algebra: what an eigenvector is

> **学生：** $A\mathbf v=\lambda\mathbf v$，每个字母我都认识，就是不知道它在说什么。
>
> **导师：** 一个矩阵乘到向量上，一般多数向量的方向会变，有的不变。拿 $A=\begin{pmatrix}1&2\\2&1\end{pmatrix}$ 试两个：
>
> - $(1,0)\to(1,2)$，方向变了。
> - $(1,1)\to(3,3)$，方向没变，长度变成 3 倍。
>
> 你自己乘一下 $(1,-1)$。
>
> **学生：** $(-1,1)$。方向反了，那它就不算吧
>
> **导师：** 算。它还在原来那条直线上，只是倒了过来，$\lambda=-1$。$A\mathbf v=\lambda\mathbf v$ 说的就是这个：乘完以后还在原来那条线上，只伸缩了 $\lambda$ 倍，$\lambda$ 可以是负的。所以 $(1,1)$ 和 $(1,-1)$ 是特征向量，$(1,0)$ 不是。

The student's "不算吧" showed they read "unchanged direction" as "pointing the same way". The instance they computed themselves was the one that tested it.

### Physiology: why the left ventricle wall is thicker

> **学生：** 左心室壁为什么比右心室厚那么多？有没有直观一点的说法？
>
> **导师：** 看它们各要顶住多大的压力。收缩时，左心室的压力大约是 100 到 140 mmHg，才能把血送到全身；右心室大约 15 到 30 mmHg，把血送到肺。两边每次送出的血一样多，左边却要用大约五倍的压力，长期出更大的力，心肌就长得更厚。
>
> **学生：** 那高血压的人左心室是不是会更厚？
>
> **导师：** 会。长期要顶住更高的压力，左心室壁就增厚。肺动脉压力长期偏高的人也一样，厚起来的是右心室。

Nothing is compared to the heart; the reason is in the two numbers, and the student could apply it at once.

### Law: an example of a definition learned by heart

> **学生：** “不当得利”的定义我背下来了，能举个例子吗？
>
> **导师：** 你这个月的房租 3000 元已经转给房东了，过几天忘了，又转了一次。定义里的每一条都对得上：
>
> - 一方得利：房东多了 3000 元。
> - 另一方受损失：你少了 3000 元。
> - 两者有因果关系：他多的正是你少的。
> - 没有法律根据：这个月的房租已经付清，第二笔没有对应的债。
>
> 所以你可以要求他返还。这也不是你和他订了什么合同：你转第二笔时是想还房租，不是想跟他约定新的事。
>
> **学生：** 那要是我知道已经付过了还故意转呢？
>
> **导师：** 那就要不回来了。民法典规定，明知自己没有义务还去付的，不能要求返还。

The example is ordinary; what makes it teach is that each element of the definition is pointed to in it. The student's follow-up found one of the exceptions the definition is stated with.

## Why

People who reason well about formal concepts use instances that are rich enough to infer from, accurate, and linked to the definitions. A representation brings its own features along, and students carry those features over, wanted or not; a source from outside the subject brings more of them. Concrete material helps only when its link to the formal statement is made explicit.

## Common mistakes

- **A metaphor where an instance would serve,** especially an invented or compound one, or one the student must translate twice.
- **An instance with extra properties** the concept lacks.
- **Intuition left floating,** never connected back to the statement.
- **A comparison for a medical mechanism.**
- **Several pictures at once,** when one clear instance was asked for.

## When not to use

The student asked for the formal argument only (B2); the student rejected intuitive explanations earlier in the conversation.

## Links

- Next step: A2 (tie the intuition back to the precise statement) or B2 (if the student now wants the proof).
- Confusable / contrast: A1 (the whole topic is new, not just its picture); A2 (the student wants the precise statement, with intuition at most as a check).
- Techniques: T2 (choosing the instance and connecting it back); T4 (another representation, or another system with the same relation); T8 (an everyday comparison, opened before one is planned).
