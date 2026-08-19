import { redirect } from "next/navigation";

// Personal single-user app: there's no marketing site or sign-in, so the root
// just drops straight into the desk.
export default function Page() {
  redirect("/dashboard");
}
