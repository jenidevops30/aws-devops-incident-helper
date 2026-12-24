export default function Architecture() {
  const architectureNodes = [
    {
      icon: 'web',
      title: 'React Frontend',
      desc: 'AWS Amplify',
      badge: 'Client Tier',
    },
    {
      icon: 'api',
      title: 'API Gateway',
      desc: 'HTTP API',
      badge: 'API Gateway',
    },
    {
      icon: 'data_object',
      title: 'AWS Lambda',
      desc: 'Python 3.11 (documented runtime)',
      badge: 'Compute Engine',
    },
    {
      icon: 'psychology',
      title: 'Amazon Bedrock',
      desc: 'Nova Lite (APAC inference profile)',
      badge: 'Generative AI',
    },
  ];

  const highlights = [
    'IAM role-based permissions',
    'Managed serverless compute',
    'Browser-side incident history',
    'Operator-reviewed diagnostics',
    'No server fleet to maintain',
  ];

  return (
    <section className="section" id="architecture">
      <div className="container">
        <div className="section-header">
          <span className="section-eyebrow">SYSTEM DESIGN</span>
          <h2 className="section-title">Built with AWS</h2>
          <p className="section-subtitle">
            A serverless request flow using managed AWS services.
          </p>
        </div>

        <div className="arch-grid">
          <div className="arch-flow-card">
            <div className="arch-topology-header">DATA FLOW TOPOLOGY</div>
            <div className="arch-steps-chain">
              {architectureNodes.map((node, idx) => (
                <div key={idx} className="arch-node-wrapper">
                  <div className="arch-node">
                    <div className="arch-node-icon-box">
                      <span className="material-symbols-outlined">{node.icon}</span>
                    </div>
                    <div className="arch-node-info">
                      <h4>{node.title}</h4>
                      <p>{node.desc}</p>
                    </div>
                    <span className="arch-node-badge">{node.badge}</span>
                  </div>
                  {idx < architectureNodes.length - 1 && (
                    <div className="arch-chain-arrow" aria-hidden="true">
                      <span className="material-symbols-outlined">east</span>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>

          <div className="arch-side-card">
            <span className="arch-side-badge">SERVERLESS ADVANTAGE</span>
            <h3>Zero Infrastructure Management</h3>
            <p className="arch-side-desc">
              The documented design uses managed serverless services and role-based permissions. Actual scaling behaviour, security posture and compliance require environment-specific validation.
            </p>
            <ul className="arch-check-list">
              {highlights.map((item, idx) => (
                <li key={idx} className="arch-check-item">
                  <span className="material-symbols-outlined arch-check-icon">check</span>
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </section>
  );
}
