export default function Features() {
  const features = [
    {
      icon: 'warning',
      title: 'Severity Assessment',
      desc: 'Instantly grade incident impact from low operational nuisance to critical sev-1 service outage.',
    },
    {
      icon: 'psychology',
      title: 'Likely Causes',
      desc: 'Suggest plausible infrastructure misconfigurations, IAM permission gaps, or resource bottlenecks for an engineer to verify.',
    },
    {
      icon: 'checklist',
      title: 'Recommended Checks',
      desc: 'Practical diagnostic checks to help engineers gather evidence and narrow the fault domain.',
    },
    {
      icon: 'build',
      title: 'Remediation Guidance',
      desc: 'Review-first remediation recommendations to assess after the underlying cause has been verified.',
    },
    {
      icon: 'terminal',
      title: 'AWS CLI Commands',
      desc: 'Read-only AWS CLI diagnostic suggestions with placeholders or supplied resource details. Review before running.',
    },
    {
      icon: 'speed',
      title: 'AI-Assisted Diagnostics',
      desc: 'Structured incident guidance powered by Amazon Bedrock Nova Lite. Response time depends on input, model and service conditions.',
    },
  ];

  return (
    <section className="section section-alt" id="features">
      <div className="container">
        <div className="section-header">
          <span className="section-eyebrow">CAPABILITIES</span>
          <h2 className="section-title">What You Get</h2>
          <p className="section-subtitle">
            Comprehensive diagnostics designed for high-velocity DevOps teams.
          </p>
        </div>

        <div className="features-grid">
          {features.map((feature, idx) => (
            <div key={idx} className="feature-card">
              <div className="feature-icon-box" aria-hidden="true">
                <span className="material-symbols-outlined feature-symbol">{feature.icon}</span>
              </div>
              <h3 className="feature-title">{feature.title}</h3>
              <p className="feature-desc">{feature.desc}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
