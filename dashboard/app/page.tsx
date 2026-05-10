import { redirect } from "next/navigation"
import { auth, signIn } from "@/lib/auth"

export default async function Home() {
 const session = await auth()
 if (session?.accessToken) {
 redirect("/patients")
 }

 return (
 <main className="mx-auto flex max-w-md flex-1 flex-col items-center justify-center gap-6 p-8 text-center">
 <h1 className="text-2xl font-semibold">OpenEMR Patient Dashboard</h1>
 <p className="text-sm text-neutral-600 ">
 Sign in with your OpenEMR account to view patient charts.
 </p>
 <form
 action={async () => {
 "use server"
 await signIn("openemr", { redirectTo: "/patients" })
 }}
 >
 <button
 type="submit"
 className="rounded-md bg-[var(--primary)] px-4 py-2 text-sm font-medium text-white hover:bg-[var(--primary-light)]"
 >
 Sign in with OpenEMR
 </button>
 </form>
 </main>
 )
}
