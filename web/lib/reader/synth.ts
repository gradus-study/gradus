// MIT-licensed project file (not derived from DeepTutor sources).

import type {
  ReaderBook,
  ReaderDataSource,
  ReaderPage,
  ReaderToc,
} from "@/core/reading/types";

const BOOK: ReaderBook = {
  id: "synth-lighthouse-notes",
  title: "北岬灯塔养护札记",
  authors: ["演示用作者"],
  language: "zh",
};

function placeholderPageImage(pageNumber: number, caption: string): string {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="900" height="1200" viewBox="0 0 900 1200">
  <rect width="900" height="1200" fill="#f4f1ea"/>
  <rect x="52" y="52" width="796" height="1096" fill="none" stroke="#c8c1b4"/>
  <circle cx="450" cy="370" r="118" fill="none" stroke="#35605a" stroke-width="8"/>
  <path d="M450 252v236M332 370h236" stroke="#35605a" stroke-width="8"/>
  <text x="450" y="580" text-anchor="middle" font-family="sans-serif" font-size="46" fill="#2d3330">LIGHTHOUSE NOTES</text>
  <text x="450" y="646" text-anchor="middle" font-family="sans-serif" font-size="34" fill="#59625c">PAGE ${pageNumber}</text>
  <text x="450" y="738" text-anchor="middle" font-family="sans-serif" font-size="26" fill="#59625c">${caption}</text>
  <text x="450" y="1060" text-anchor="middle" font-family="sans-serif" font-size="20" fill="#8b918c">SYNTHETIC DEMO PAGE</text>
</svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

/**
 * A fictional demo book.
 *
 * Every sentence is written for this fixture. Page 1 is clean reflow, page 2
 * exists only as an image, and page 3 carries a deliberately low-quality
 * reflow so the reader's fallback is visible without a backend.
 */
export class SynthReaderDataSource implements ReaderDataSource {
  async getBook(): Promise<ReaderBook> {
    return { ...BOOK };
  }

  async getToc(): Promise<ReaderToc> {
    return {
      bookId: BOOK.id,
      pages: [
        {
          id: "synth-p-1",
          title: "涨潮之前",
          chapterId: "synth-ch-1",
          chapterTitle: "第一章　潮声与灯位",
          index: 0,
        },
        {
          id: "synth-p-2",
          title: "风从海上来",
          chapterId: "synth-ch-1",
          chapterTitle: "第一章　潮声与灯位",
          index: 1,
        },
        {
          id: "synth-p-3",
          title: "夜航记录",
          chapterId: "synth-ch-2",
          chapterTitle: "第二章　盐雾中的记录",
          index: 2,
        },
        {
          id: "synth-p-4",
          title: "铜锈与旧刻度",
          chapterId: "synth-ch-2",
          chapterTitle: "第二章　盐雾中的记录",
          index: 3,
        },
        {
          id: "synth-p-5",
          title: "最后一班夜岗",
          chapterId: "synth-ch-3",
          chapterTitle: "第三章　换灯之前",
          index: 4,
        },
      ],
    };
  }

  async getPage(_bookId: string, pageId: string): Promise<ReaderPage> {
    const page = this.pages().find((candidate) => candidate.id === pageId);
    if (!page) throw new Error(`Page ${pageId} not found`);
    return { ...page, blocks: [...page.blocks] };
  }

  private pages(): ReaderPage[] {
    return [
      {
        id: "synth-p-1",
        bookId: BOOK.id,
        title: "涨潮之前",
        chapterId: "synth-ch-1",
        chapterTitle: "第一章　潮声与灯位",
        index: 0,
        quality: "ok",
        imageUrl: placeholderPageImage(1, "BEFORE HIGH TIDE"),
        blocks: [
          {
            id: "synth-b-1-1",
            html: "<p>清晨五点，北岬的雾还没有散。守塔人先把铜钥匙挂在门后的第二枚钉子上，再沿石阶走到灯室，确认昨夜留下的水汽没有凝在透镜内侧。</p>",
          },
          {
            id: "synth-b-1-2",
            html: "<h2>一盏灯的三件事</h2><p>札记把每日的检查分成三项：灯芯是否平稳、透镜是否有盐痕、备用油罐是否封好。顺序不能颠倒，因为前一项的结果会改变后一项的做法。</p>",
          },
          {
            id: "synth-b-1-3",
            html: "<p>做完这些，海面刚好露出一条灰色的线。守塔人回到桌边，在潮汐簿上写下时间，并把窗缝里灌进来的风声记成一个短横。</p>",
          },
        ],
      },
      {
        id: "synth-p-2",
        bookId: BOOK.id,
        title: "风从海上来",
        chapterId: "synth-ch-1",
        chapterTitle: "第一章　潮声与灯位",
        index: 1,
        quality: "missing",
        imageUrl: placeholderPageImage(2, "WIND FROM THE SEA"),
        blocks: [],
      },
      {
        id: "synth-p-3",
        bookId: BOOK.id,
        title: "夜航记录",
        chapterId: "synth-ch-2",
        chapterTitle: "第二章　盐雾中的记录",
        index: 2,
        quality: "low",
        imageUrl: placeholderPageImage(3, "NIGHT WATCH LOG"),
        blocks: [
          {
            id: "synth-b-3-1",
            html: "<p>夜航这一段的重排版本把表格挤在了一起，行与行之间失去对应关系，因此只能作为质量回落的演示，不能作为正文阅读。</p>",
          },
        ],
      },
      {
        id: "synth-p-4",
        bookId: BOOK.id,
        title: "铜锈与旧刻度",
        chapterId: "synth-ch-2",
        chapterTitle: "第二章　盐雾中的记录",
        index: 3,
        quality: "ok",
        imageUrl: placeholderPageImage(4, "BRASS AND OLD SCALES"),
        blocks: [
          {
            id: "synth-b-4-1",
            html: "<p>雨停以后，守塔人把风向标的底座拆下来，用细布擦去铜锈。刻度盘上的数字已经磨浅，只有正北和西南两处还清楚。</p>",
          },
          {
            id: "synth-b-4-2",
            html: "<p>他在札记里画了一张很小的图，标出每一道划痕的方向。图旁只写了一句：<strong>旧刻度不是装饰，它记录风曾经怎样吹过。</strong></p>",
          },
        ],
      },
      {
        id: "synth-p-5",
        bookId: BOOK.id,
        title: "最后一班夜岗",
        chapterId: "synth-ch-3",
        chapterTitle: "第三章　换灯之前",
        index: 4,
        quality: "ok",
        imageUrl: placeholderPageImage(5, "THE LAST NIGHT WATCH"),
        blocks: [
          {
            id: "synth-b-5-1",
            html: "<p>新灯运到岛上的那天，守塔人仍按旧顺序擦了一遍透镜。晚饭后，他把用了多年的灯芯剪短一截，放进铁盒，留给下一班人作样本。</p>",
          },
          {
            id: "synth-b-5-2",
            html: "<p>夜里十点，灯第一次以新的亮度转起来。海面比往常更白，远处的船影却更安静。守塔人在最后一页写下：换灯不是结束，是让后来的人接着记录。</p>",
          },
        ],
      },
    ];
  }
}
