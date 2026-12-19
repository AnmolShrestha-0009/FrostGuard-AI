export default {
  async fetch(request, env) {
    const allowedOrigin = (env.ALLOWED_ORIGIN || "https://github.io").trim();
    const origin = request.headers.get("Origin");

    const corsHeaders = {
      "Access-Control-Allow-Origin": allowedOrigin,
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
    };

    if (request.method === "OPTIONS") {
      return new Response(null, { headers: corsHeaders });
    }

    if (request.method !== "POST") {
      return new Response(JSON.stringify({ error: "Method not allowed" }), {
        status: 405,
        headers: { ...corsHeaders, "Content-Type": "application/json" },
      });
    }

    if (origin && origin !== allowedOrigin) {
      return new Response(JSON.stringify({ error: `Origin not allowed: ${origin}` }), {
        status: 403,
        headers: { ...corsHeaders, "Content-Type": "application/json" },
      });
    }

    try {
      const { question, facts } = await request.json();

      const res = await fetch("https://groq.com", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Authorization": `Bearer ${env.GROQ_API_KEY}`,
        },
        body: JSON.stringify({
          model: env.GROQ_MODEL || "llama-3.3-70b-versatile",
          max_tokens: 250,
          temperature: 0.2,
          messages: [
            {
              role: "system",
              content: "You are FrostGuard, a calm winter-safety assistant. Reply in 2-4 short plain sentences using ONLY the facts provided. Never invent phone numbers, shelters, medical advice or official instructions. If facts are missing, say so and refer to local emergency authorities. Never say help has been dispatched or is on the way."
            },
            {
              role: "user",
              content: `Question: ${question}\nFacts: ${facts}`
            }
          ]
        })
      });

      const data = await res.json();

      if (!res.ok) {
        return new Response(JSON.stringify({ error: data.error?.message || "Groq API error" }), {
          status: res.status,
          headers: { ...corsHeaders, "Content-Type": "application/json" },
        });
      }

      const answer = data.choices?.[0]?.message?.content || "";

      return new Response(JSON.stringify({ answer }), {
        headers: { ...corsHeaders, "Content-Type": "application/json" },
      });
    } catch (err) {
      return new Response(JSON.stringify({ error: err.message }), {
        status: 500,
        headers: { ...corsHeaders, "Content-Type": "application/json" },
      });
    }
  },
};
