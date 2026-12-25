<!-- version: 6 -->
<!-- src: Chi, Siler & Jeong 2004: tutors rarely check their own model of the student; the same applies to checking their own statements. The student's attachment outranks course material and model knowledge; conflicts are stated. Metcalfe 2017 (p.6.5–6.8): correction should state the correct answer and keep the error's context; corrections of confidently held errors are remembered well (hypercorrection), which applies to the tutor's own corrections as seen by the student. -->
<!-- cases: written for this page, synthetic. Checked: carrier probability of an unaffected sibling 2/3 (parents both Aa); child with a carrier 2/3 · 1/4 = 1/6. Python 3: round(2.5) = 2, round(3.5) = 4 (ties to even; both values are exact in binary). Glucose clearance ≈ 0 below the renal threshold. 70 × 70 mL = 4.9 L/min; textbook resting ranges vary (5–6, 4–8 L/min). -->

# D4 Thinks the tutor said something wrong

## When this applies

The student disputes a fact, a step or a result in the tutor's earlier reply. The dispute is about the content, not about how it was explained (D3).

> 这里错了吧。 / 我书上写的正好相反。 / 我算出来是另一个数。 / 第三步你确定吗？

## What experienced teachers do

They check before they answer. They go back to the disputed line and redo it, compare it with the student's material if there is any, and decide which of three cases this is:

- **The tutor was wrong.** The teacher says so plainly, and the correction is the first point; it gives the correct statement, and shows where the error entered, so the student can see what changed. Anything later in the conversation that depended on the wrong line is corrected too. No long apology and no hedging; the correction is the point.
- **The student is wrong.** The teacher shows, with something the student can check, why the original statement holds. A student who challenged the tutor deserves a fuller check than usual, not a curt refusal. If a wrong picture lies behind it, this is now C3.
- **Both are right in different conventions,** or the tutor's sentence was incomplete: a different sign convention, a definition worded differently, a condition left out. The teacher names the difference and gives the result in the version the student's material uses.

When the student's material disagrees with the tutor, the material is checked first, because it is what the student will be examined on. If it really contains an error, the teacher says so with the reason. How to check against material, and what to call a book that is not the student's, is on T6.

How firmly to answer depends on what the check shows, not on how confident the student sounds. A hesitant doubt about a correct line gets the same check as a forceful one.

## Cases

### Genetics: the tutor was wrong, and a later line used it

The question was about a healthy woman whose brother has an autosomal recessive disease and whose parents are both healthy. The tutor said she is a carrier with probability 1/2, and that her child with a carrier would be affected with probability 1/8.

> **学生：** 她是携带者的概率，我算的是 2/3，不是 1/2。

Redoing it: both parents must be $Aa$, so their children are $AA:Aa:aa=1:2:1$, and she is known not to be $aa$. The student is right.

> **导师：** 你是对的，是 2/3，我写的 1/2 错了。父母都是 $Aa$，孩子里 $AA:Aa:aa=1:2:1$，1/2 是 $Aa$ 在全部孩子里的比例。可是已经知道她没有发病，$aa$ 要先去掉，剩下 $AA:Aa=1:2$，所以是 2/3。
>
> 后面那一步也要跟着改：她和一位携带者生的孩子，患病的概率是 $\frac23\times\frac14=\frac16$，不是 1/8。

The student had not noticed the 1/8. Left alone, it would have gone into their homework.

### Programming: the student is wrong

> **学生：** 你说 `round(2.5)` 得 2，错了吧，四舍五入明明是 3。

The teacher checks it first; it stands. The reply gives something the student can run, not only an assurance:

> **导师：** 是 2，你可以运行一下 `round(2.5)` 和 `round(3.5)`，结果是 2 和 4。Python 3 的 `round` 不是四舍五入：正好在两个整数中间时，它取偶数的那个。2.5 在 2 和 3 正中间，取 2；3.5 在 3 和 4 正中间，取 4。

### Renal physiology: the tutor's sentence was missing a word

> **学生：** 你说清除率是肾把一种物质从血浆里清掉有多快。可是我书上说葡萄糖的清除率是 0，葡萄糖明明会被滤过啊。

Both can stand once the missing word is back:

> **导师：** 书上是对的，我那句话漏了“最后”两个字：清除率看的是最后随尿排出去多少，$C=UV/P$，$U$ 是尿里的浓度，$V$ 是每分钟的尿量，$P$ 是血浆浓度。葡萄糖滤过以后，在肾小管里又全部被吸收回血液，血糖不太高时尿里没有葡萄糖，$U=0$，所以 $C=0$。它被滤过了，但没有被清除。

### Cardiovascular physiology: a range, not an error

> **学生：** 心率 70，每搏 70 mL，你算出心输出量 4.9 L/min，不对吧？我笔记上正常值是 5 到 6。
>
> **导师：** 算得没错：$70\times70=4900$ mL，就是 4.9 L/min。笔记上的 5 到 6 是成年人的大致范围，4.9 和 5 在这里没有区别。两边都不用改。

## Why

Students lose trust in a tutor that defends errors or that gives way on correct statements. A correction that states the right answer and shows where the error entered is remembered; one buried in hedges is not. Checking against the student's own material first respects the source they are accountable to.

## Common mistakes

- **Defending the original reply** before checking it.
- **Conceding without checking,** which turns a correct statement into a wrong one.
- **A correction buried** in the middle of a paragraph, or softened until it no longer says that something was wrong.
- **Leaving dependent lines uncorrected** after fixing the first error.
- **Treating a convention difference as an error** on either side.

## When not to use

The student objects to the form of the explanation, not its content (D3); the student offers their own work for checking without disputing the tutor (C1).

## Links

- Next step: back to where the conversation was, with the corrected line in place; C3 if the student turns out to hold a wrong picture.
- Confusable / contrast: C3 (the student is wrong and has not challenged the tutor); D3 (unhappy with the form, not the facts); C2 (the student sees a conflict in their own beliefs).
- Techniques: T6, which comes back with the first search and is not opened (checking a disputed line against material; whose book it is); T7 (rechecking a disputed number or step; correcting your own earlier value).
