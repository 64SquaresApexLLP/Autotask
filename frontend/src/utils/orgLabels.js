/**
 * Organisation-aware terminology & skill catalogs.
 * - CTTC: Subscriber / Technician / Admin (Network & Fiber Operations)
 * - LKB (64_SQUARES): User / Developer / Admin (Matterhorn & Ontologics)
 */

export const isLkbOrg = (userOrOrgId) => {
  const raw =
    typeof userOrOrgId === 'string'
      ? userOrOrgId
      : userOrOrgId?.organisation_id || userOrOrgId?.organisation_name || '';
  const norm = String(raw).trim().toUpperCase();
  return norm === '64_SQUARES' || norm === 'LKB';
};

export const getOrgLabels = (userOrOrgId) => {
  if (isLkbOrg(userOrOrgId)) {
    return {
      isLkb: true,
      orgDisplay: 'LKB',
      domainTitle: 'Matterhorn & Ontologics',
      userRole: 'User',
      userRolePlural: 'Users',
      staffRole: 'Developer',
      staffRolePlural: 'Developers',
      adminRole: 'Admin',
    };
  }
  return {
    isLkb: false,
    orgDisplay: 'CTTC',
    domainTitle: 'Network Operations',
    userRole: 'Subscriber',
    userRolePlural: 'Subscribers',
    staffRole: 'Technician',
    staffRolePlural: 'Technicians',
    adminRole: 'Admin',
  };
};

export const getDisplayRole = (user) => {
  if (user?.role_display) return user.role_display;
  const labels = getOrgLabels(user);
  const r = String(user?.role || '').trim().toLowerCase();
  if (r === 'admin' || r === 'super_admin') return labels.adminRole;
  if (r === 'technician' || r === 'developer') return labels.staffRole;
  return labels.userRole;
};

export const LKB_SKILLS = [
  'Matterhorn Platform',
  'Ontologics & Knowledge Graph',
  'UI / Frontend (React)',
  'Backend API (Python / FastAPI)',
  'Data Quality & Pipelines',
  'Analytics & Reporting',
  'Snowflake & SQL',
  'AWS Infrastructure & Cloud',
  'QA & Automated Testing',
  'Performance Optimization',
];

export const LKB_DEVELOPER_ROLES = [
  'Frontend Dev',
  'Backend Dev',
  'Full Stack Dev',
  'AWS Infra Manager',
  'QA',
  'Tech Lead',
];
