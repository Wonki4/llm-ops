import { getTranslations } from "next-intl/server";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { LogoMark } from "@/components/logo";

export default async function LoginPage() {
  const t = await getTranslations("auth");
  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/30">
      <Card className="w-full max-w-md">
        <CardHeader className="text-center">
          <CardTitle className="flex items-center justify-center gap-2.5 text-2xl font-bold">
            <LogoMark className="size-7" />
            LLM Ops
          </CardTitle>
          <CardDescription>{t("loginSubtitle")}</CardDescription>
        </CardHeader>
        <CardContent>
          <a href="/api/proxy/auth/login?return_to=/teams">
            <Button className="w-full" size="lg">
              {t("ssoLogin")}
            </Button>
          </a>
        </CardContent>
      </Card>
    </div>
  );
}
