import React from 'react';
import { Settings, Wrench, Code2, FileText, Users, BarChart3, CheckSquare, AlertCircle, List, Timer, Network, ShieldCheck, Truck, BookOpen } from 'lucide-react';
import useAuth from '../hooks/useAuth';
import { NavLink } from 'react-router-dom';
import { getOrgLabels } from '../utils/orgLabels.js';

const Sidebar = () => {
  const { user } = useAuth();
  const orgLabels = getOrgLabels(user);
  const StaffIcon = orgLabels.isLkb ? Code2 : Wrench;
  const hasFeature = (featureKey) => {
    if (!user?.features || typeof user.features[featureKey] === 'undefined') {
      return !user?.organisation_id || user.organisation_id === 'CTTC';
    }
    return Boolean(user.features[featureKey]);
  };

  const userMenuItems = [
    { icon: FileText, label: 'Submit Request', path: '/user' },
    { icon: BarChart3, label: 'Track Status', path: '/user/track-status' },
    { icon: Settings, label: 'My Profile', path: '/user/profile' }
  ];

  const technicianMenuItems = [
    { icon: StaffIcon, label: 'Dashboard', path: '/technician/dashboard' },
    { icon: List, label: 'My Tickets', path: '/technician/my-tickets' },
    ...(hasFeature('network_ontology') ? [{ icon: Network, label: 'Network Ontology', path: '/technician/ontology' }] : []),
    { icon: Timer, label: 'MTTR Report', path: '/technician/mttr-report' },
    { icon: BookOpen, label: 'Ticket Time Guide', path: '/technician/guide' },
  ];

  const adminMenuItems = [
    { icon: CheckSquare, label: 'Executive Dashboard', path: '/admin/tickets-report' },
    { icon: StaffIcon, label: `${orgLabels.staffRolePlural} & Shifts`, path: '/admin/technicians' },
    { icon: Users, label: 'User Management', path: '/admin/users' },
    { icon: Timer, label: 'Reports', path: '/admin/wider-mttr' },
    ...(hasFeature('ont_truck_roll') ? [{ icon: Truck, label: 'ONT Truck Roll Report', path: '/admin/ont-truck-roll' }] : []),
    ...(hasFeature('network_ontology') ? [{ icon: Network, label: 'Network Ontology', path: '/technician/ontology' }] : [])
  ];

  const menuItems = user?.role === 'admin'
    ? adminMenuItems
    : user?.role === 'user'
      ? userMenuItems
      : technicianMenuItems;

  return (
    <aside className="w-64 bg-white shadow-sm border-r border-gray-200 min-h-screen">
      <nav className="p-6">
        <div className="space-y-2">
          {menuItems.map((item, index) => (
            <NavLink
              to={item.path}
              key={index}
              className={({ isActive }) =>
                `w-full flex items-center space-x-3 px-4 py-3 rounded-lg transition-colors text-base ${
                  isActive
                    ? 'bg-[#E9F1FA] text-[#00ABE4] font-semibold'
                    : 'text-gray-700 hover:bg-[#E9F1FA] hover:text-[#00ABE4]'
                }`
              }
            >
              <item.icon className="w-5 h-5" />
              <span>{item.label}</span>
            </NavLink>
          ))}
        </div>
      </nav>
    </aside>
  );
};

export default Sidebar;
