========
Fixtures
========

unused_tcp_port
===============
.. deprecated:: 2.0.0
   Another process can take the port before the test binds it.
   Bind to port 0 and read the port from the bound socket instead.

Finds and yields a single unused TCP port on the localhost interface.

unused_tcp_port_factory
=======================
.. deprecated:: 2.0.0
   Another process can take the port before the test binds it.
   Bind to port 0 and read the port from the bound socket instead.

A callable which returns a different unused TCP port each invocation.

.. code-block:: python

    def a_test(unused_tcp_port_factory):
        _port1, _port2 = unused_tcp_port_factory(), unused_tcp_port_factory()

unused_udp_port and unused_udp_port_factory
===========================================
.. deprecated:: 2.0.0
   Another process can take the port before the test binds it.
   Bind to port 0 and read the port from the bound socket instead.

Works just like their TCP counterparts but returns unused UDP ports.
