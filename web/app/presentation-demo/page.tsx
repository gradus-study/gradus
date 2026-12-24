// MIT-licensed project file (not derived from DeepTutor sources).
import { notFound } from 'next/navigation'
import { PresentationDemo } from '@/components/common/presentation/PresentationDemo'

export default function PresentationDemoPage() {
  if (process.env.NODE_ENV === 'production') notFound()
  return <PresentationDemo />
}
